"""
Tests for Memory Lifecycle (issue #281 P2):

  - half_life_for / effective_confidence — pure-function math
  - recall records access without renewing a stale fact's decay clock
  - State transitions: recent → archived → deleted (two-stage)
  - Milestone facts never decay (except knowledge / 365d)
  - Relational decay covers all sources (fixes #299)
  - DecayCycleResult preserves legacy contract
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, UTC

import pytest
import pytest_asyncio

from loom.core.memory.episodic import EpisodicMemory
from loom.core.memory.governance import MemoryGovernor
from loom.core.memory.lifecycle import (
    MemoryLifecycle,
    effective_confidence,
    half_life_for,
)
from loom.core.memory.ontology import (
    DOMAIN_KNOWLEDGE,
    DOMAIN_PROJECT,
    DOMAIN_SELF,
    DOMAIN_USER,
    TEMPORAL_ARCHIVED,
    TEMPORAL_MILESTONE,
    TEMPORAL_RECENT,
)
from loom.core.memory.procedural import ProceduralMemory
from loom.core.memory.relational_bridge import RelationalEntry, upsert_triple
from loom.core.memory.semantic import SemanticEntry, SemanticMemory
from loom.core.memory.store import SQLiteStore


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def db_conn(tmp_path):
    s = SQLiteStore(str(tmp_path / "lifecycle.db"))
    await s.initialize()
    async with s.connect() as db:
        yield db


@pytest_asyncio.fixture
async def memories(db_conn):
    # #451 phase B: relational triples live in SemanticMemory via the bridge.
    return (
        SemanticMemory(db_conn),
        ProceduralMemory(db_conn),
        EpisodicMemory(db_conn),
    )


# ---------------------------------------------------------------------------
# Pure-function tests
# ---------------------------------------------------------------------------

class TestHalfLifeTable:
    def test_self_recent_180d(self):
        assert half_life_for(DOMAIN_SELF, TEMPORAL_RECENT) == 180.0

    def test_user_project_knowledge_recent_90d(self):
        # Per N1 concession: knowledge/recent raised to 90 (was 60)
        assert half_life_for(DOMAIN_USER, TEMPORAL_RECENT) == 90.0
        assert half_life_for(DOMAIN_PROJECT, TEMPORAL_RECENT) == 90.0
        assert half_life_for(DOMAIN_KNOWLEDGE, TEMPORAL_RECENT) == 90.0

    def test_milestone_inf_except_knowledge(self):
        assert half_life_for(DOMAIN_SELF, TEMPORAL_MILESTONE) == math.inf
        assert half_life_for(DOMAIN_USER, TEMPORAL_MILESTONE) == math.inf
        assert half_life_for(DOMAIN_PROJECT, TEMPORAL_MILESTONE) == math.inf
        assert half_life_for(DOMAIN_KNOWLEDGE, TEMPORAL_MILESTONE) == 365.0

    def test_archived_short(self):
        assert half_life_for(DOMAIN_SELF, TEMPORAL_ARCHIVED) == 30.0
        assert half_life_for(DOMAIN_KNOWLEDGE, TEMPORAL_ARCHIVED) == 14.0

    def test_unknown_pair_falls_back_90d(self):
        assert half_life_for("ghost", "void") == 90.0


class TestEffectiveConfidence:
    def test_fresh_entry_has_full_confidence(self):
        now = datetime.now(UTC)
        eff = effective_confidence(
            confidence=1.0, updated_at=now, last_accessed_at=None,
            domain=DOMAIN_PROJECT, temporal=TEMPORAL_RECENT,
        )
        assert eff > 0.99

    def test_one_half_life_halves_confidence(self):
        old = datetime.now(UTC) - timedelta(days=90)
        eff = effective_confidence(
            confidence=1.0, updated_at=old, last_accessed_at=None,
            domain=DOMAIN_PROJECT, temporal=TEMPORAL_RECENT,
        )
        # 90d half-life on 90d-old entry → ~0.5
        assert 0.49 < eff < 0.51

    def test_milestone_self_never_decays(self):
        ancient = datetime.now(UTC) - timedelta(days=10_000)
        eff = effective_confidence(
            confidence=0.8, updated_at=ancient, last_accessed_at=None,
            domain=DOMAIN_SELF, temporal=TEMPORAL_MILESTONE,
        )
        assert eff == 0.8  # half-life is inf — no decay applied

    def test_last_accessed_does_not_renew_confidence(self):
        now = datetime(2026, 12, 2, tzinfo=UTC)
        old = now - timedelta(days=360)
        recent_access = now - timedelta(days=5)
        eff_with_access = effective_confidence(
            confidence=1.0, updated_at=old, last_accessed_at=recent_access,
            domain=DOMAIN_PROJECT, temporal=TEMPORAL_RECENT,
            now=now,
        )
        eff_without_access = effective_confidence(
            confidence=1.0, updated_at=old, last_accessed_at=None,
            domain=DOMAIN_PROJECT, temporal=TEMPORAL_RECENT,
            now=now,
        )
        assert eff_with_access == eff_without_access == 0.0625

    def test_floor_is_001(self):
        ancient = datetime.now(UTC) - timedelta(days=100_000)
        eff = effective_confidence(
            confidence=1.0, updated_at=ancient, last_accessed_at=None,
            domain=DOMAIN_KNOWLEDGE, temporal=TEMPORAL_ARCHIVED,
        )
        assert eff >= 0.01


# ---------------------------------------------------------------------------
# State transition tests
# ---------------------------------------------------------------------------

class TestSemanticTransitions:
    @pytest.mark.parametrize("entrypoint", ["lifecycle", "prune"])
    async def test_repeated_reads_do_not_prevent_two_stage_retirement(
        self, db_conn, memories, entrypoint,
    ):
        """Real access writes must not rescue old recent or archived rows.

        Also catches deleting new demotions in the same pass, changing the
        dreaming cap, or treating every milestone as immortal.
        """
        semantic, *_ = memories
        now = datetime.now(UTC)
        cases = [
            ("recent", "manual", DOMAIN_PROJECT, TEMPORAL_RECENT, 400),
            ("archived", "manual", DOMAIN_KNOWLEDGE, TEMPORAL_ARCHIVED, 100),
            ("dream", "dreaming", DOMAIN_SELF, TEMPORAL_MILESTONE, 100),
            ("external", "manual", DOMAIN_KNOWLEDGE, TEMPORAL_MILESTONE, 1500),
            ("anchor", "manual", DOMAIN_SELF, TEMPORAL_MILESTONE, 10000),
            ("fresh", "manual", DOMAIN_PROJECT, TEMPORAL_RECENT, 1),
        ]
        for key, source, domain, temporal, days in cases:
            await semantic.upsert(SemanticEntry(
                key=key, value="isolated fixture", confidence=1.0,
                source=source, domain=domain, temporal=temporal,
            ))
            await db_conn.execute(
                "UPDATE semantic_entries SET updated_at = ? WHERE key = ?",
                ((now - timedelta(days=days)).isoformat(), key),
            )
        await db_conn.commit()
        keys = [c[0] for c in cases]
        for _ in range(3):
            await semantic.mark_accessed(keys)
        before = await semantic.get("recent")
        assert before.last_accessed_at > before.updated_at

        async def cycle():
            if entrypoint == "prune":
                result = await semantic.prune_decayed()
                return result["archived"], result["deleted"]
            result = await MemoryLifecycle(db_conn).run()
            return result.semantic_archived, result.semantic_deleted

        assert await cycle() == (3, 1)
        assert await semantic.get("archived") is None
        for key in ("recent", "dream", "external"):
            assert (await semantic.get(key)).temporal == TEMPORAL_ARCHIVED
        after = await semantic.get("recent")
        assert (after.updated_at, after.last_accessed_at) == (
            before.updated_at, before.last_accessed_at,
        )
        await semantic.mark_accessed(keys)
        assert await cycle() == (0, 3)
        assert (await semantic.get("anchor")).temporal == TEMPORAL_MILESTONE
        assert (await semantic.get("fresh")).temporal == TEMPORAL_RECENT

    @pytest.mark.asyncio
    async def test_fresh_recent_row_untouched(self, db_conn, memories):
        semantic, *_ = memories
        await semantic.upsert(SemanticEntry(
            key="fresh", value="just written",
            domain=DOMAIN_PROJECT, temporal=TEMPORAL_RECENT,
        ))
        result = await MemoryLifecycle(db_conn).run()
        assert result.semantic_archived == 0
        assert result.semantic_deleted == 0
        assert (await semantic.get("fresh")).temporal == TEMPORAL_RECENT

    @pytest.mark.asyncio
    async def test_old_recent_row_demoted_to_archived(self, db_conn, memories):
        semantic, *_ = memories
        # Hand-write an entry with a 1000d-old updated_at — well past
        # archive threshold for any (domain, recent) half-life.
        old = (datetime.now(UTC) - timedelta(days=1000)).isoformat()
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("id1", "stale", "old fact", 1.0, "test", old, old,
             DOMAIN_PROJECT, TEMPORAL_RECENT),
        )
        await db_conn.commit()

        result = await MemoryLifecycle(db_conn).run()
        assert result.semantic_archived == 1
        assert result.semantic_deleted == 0
        got = await semantic.get("stale")
        assert got.temporal == TEMPORAL_ARCHIVED

    @pytest.mark.asyncio
    async def test_old_archived_row_deleted(self, db_conn, memories):
        semantic, *_ = memories
        # Already-archived row that's also too old → DELETE
        old = (datetime.now(UTC) - timedelta(days=1000)).isoformat()
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("id2", "doomed", "very old", 1.0, "test", old, old,
             DOMAIN_KNOWLEDGE, TEMPORAL_ARCHIVED),
        )
        await db_conn.commit()

        result = await MemoryLifecycle(db_conn).run()
        assert result.semantic_deleted == 1
        assert (await semantic.get("doomed")) is None

    @pytest.mark.asyncio
    async def test_knowledge_milestone_demotes_when_truly_stale(
        self, db_conn, memories,
    ):
        """B1 from PR #304 review: knowledge/milestone has 365d half-life,
        so a *very* old knowledge/milestone fact must eventually transition
        through archived → deleted via the normal pipeline. Earlier code
        excluded ALL milestones from demote, breaking this design intent."""
        semantic, *_ = memories
        # 5000d is enough for 365d half-life to drop confidence well below
        # the 0.1 threshold (1.0 * 2^(-5000/365) ≈ 1e-4).
        ancient = (datetime.now(UTC) - timedelta(days=5000)).isoformat()
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("kmile", "stale_external", "outdated knowledge", 1.0, "manual",
             ancient, ancient, DOMAIN_KNOWLEDGE, TEMPORAL_MILESTONE),
        )
        await db_conn.commit()

        result = await MemoryLifecycle(db_conn).run()
        assert result.semantic_archived == 1, (
            "knowledge/milestone with 365d half-life MUST be demotable "
            "once eff_conf < threshold — otherwise the 365d entry in "
            "_HALF_LIFE_TABLE is meaningless"
        )
        assert (await semantic.get("stale_external")).temporal == TEMPORAL_ARCHIVED

    @pytest.mark.asyncio
    async def test_milestone_self_survives_extreme_age(self, db_conn, memories):
        semantic, *_ = memories
        ancient = (datetime.now(UTC) - timedelta(days=10_000)).isoformat()
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("id3", "core", "agent identity", 1.0, "manual", ancient, ancient,
             DOMAIN_SELF, TEMPORAL_MILESTONE),
        )
        await db_conn.commit()

        result = await MemoryLifecycle(db_conn).run()
        assert result.semantic_archived == 0
        assert result.semantic_deleted == 0
        assert (await semantic.get("core")) is not None

    @pytest.mark.asyncio
    async def test_demote_does_not_double_into_delete_same_cycle(
        self, db_conn, memories,
    ):
        """A row demoted in this cycle must not be deleted in the same pass.
        Otherwise the second-chance archived state is meaningless."""
        semantic, *_ = memories
        old = (datetime.now(UTC) - timedelta(days=1000)).isoformat()
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("id4", "borderline", "old", 1.0, "test", old, old,
             DOMAIN_PROJECT, TEMPORAL_RECENT),
        )
        await db_conn.commit()

        result = await MemoryLifecycle(db_conn).run()
        # First cycle: row was recent → archived, NOT deleted
        assert result.semantic_archived == 1
        assert result.semantic_deleted == 0
        assert (await semantic.get("borderline")).temporal == TEMPORAL_ARCHIVED


class TestRelationalCoverage:
    """Issue #299 fix: relational decay must not be limited to
    ``source='dreaming'``. Since #451 phase B the triples live in
    ``semantic_entries`` via the bridge — the semantic decay path
    handles them by construction."""

    @pytest.mark.asyncio
    async def test_non_dreaming_source_is_examined(self, db_conn, memories):
        semantic, *_ = memories
        old = (datetime.now(UTC) - timedelta(days=1000)).isoformat()
        for sub, src in [("a", "user"), ("b", "agent"), ("c", "skill_eval")]:
            # Insert as bridge-shaped rel:* semantic rows directly.
            await db_conn.execute(
                "INSERT INTO semantic_entries (id, key, value, confidence, "
                "source, metadata, created_at, updated_at, domain, temporal) "
                "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
                (
                    f"id_{sub}",
                    f"rel:{sub}::rel",
                    f"{sub} rel x",
                    1.0,
                    src,
                    old,
                    old,
                    DOMAIN_PROJECT,
                    TEMPORAL_RECENT,
                ),
            )
        await db_conn.commit()

        result = await MemoryLifecycle(db_conn).run()
        # All three should be archived alongside ordinary semantic facts.
        assert result.semantic_examined >= 3
        assert result.semantic_archived >= 3


class TestDryRun:
    @pytest.mark.asyncio
    async def test_dry_run_changes_nothing(self, db_conn, memories):
        semantic, *_ = memories
        old = (datetime.now(UTC) - timedelta(days=1000)).isoformat()
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("id5", "doomed", "old", 1.0, "test", old, old,
             DOMAIN_KNOWLEDGE, TEMPORAL_ARCHIVED),
        )
        await db_conn.commit()

        result = await MemoryLifecycle(db_conn).run(dry_run=True)
        assert result.semantic_deleted == 1  # would delete
        # ...but DB unchanged
        assert (await semantic.get("doomed")) is not None


# ---------------------------------------------------------------------------
# Integration: governance.run_decay_cycle preserves legacy contract
# ---------------------------------------------------------------------------

class TestGovernanceIntegration:
    @pytest.mark.asyncio
    async def test_run_decay_cycle_returns_archived_and_pruned(
        self, db_conn, memories,
    ):
        semantic, procedural, episodic = memories
        old = (datetime.now(UTC) - timedelta(days=1000)).isoformat()
        # one to archive, one already-archived to delete
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("a", "to_archive", "old", 1.0, "test", old, old,
             DOMAIN_PROJECT, TEMPORAL_RECENT),
        )
        await db_conn.execute(
            "INSERT INTO semantic_entries (id, key, value, confidence, source, "
            "metadata, created_at, updated_at, domain, temporal) "
            "VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)",
            ("b", "to_delete", "very old", 1.0, "test", old, old,
             DOMAIN_KNOWLEDGE, TEMPORAL_ARCHIVED),
        )
        await db_conn.commit()

        gov = MemoryGovernor(
            semantic=semantic, procedural=procedural,
            episodic=episodic, db=db_conn,
        )
        result = await gov.run_decay_cycle()

        assert result.semantic_archived == 1
        # semantic_pruned = archived + deleted (legacy contract)
        assert result.semantic_pruned == 2
        assert result.total_pruned >= 2
        assert result.total_archived == 1
