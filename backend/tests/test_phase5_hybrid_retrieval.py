"""Phase 5 · 混合检索：向量通道、融合与重排。

这一阶段的结论不是「加了一个向量通道」，而是四件被测量出来的事实。
每一件都有自己的测试，因为每一件都曾经是错的：

1. **谱系的两个 id 空间不能混用。** ``superseded_by_id`` 指向的是
   谱系表的主键，不是它代表的分钟条目 id。混用之后，时效性判定
   会静默失效——决策不再被认作"当前的结论"，重排也就无从谈起。

2. **重排是乘性的，不是加性的。** 倒数排名融合的分数量级极小
   （``1 / (k + rank)``），排名 1 与排名 10 的差距只有百分之几。
   加一个固定大小的"新鲜度奖励"，等于让新鲜压倒相关。

3. **谱系要连成链，而不是连成星。** 同一个结论被三次复述时，
   新的那次取代的是**最近一次**的措辞，而不是分数最高的那个。
   否则中间那次永远停在 active：它既是历史，又没被标记为历史。

4. **相似度必须能区分主题。** 模板化的决策文本里，两个不同项目
   的同话题决策可以与同一项目的跨轮次决策拿到同样的分数。纯
   token 重叠分不出来，必须看它们说的是不是同一件事。

以及一条元规则：

5. **两条通道各司其职。** 词法通道找"含这些词的文档"，向量通道
   找"讲同一件事的文档"。离线哈希嵌入只认字面相同的词，它认不出
   "灰度发布"和"分批放量"是一回事——所以它没有召回增益，策略
   必须按提供者的真实能力分流，而不是无脑都开。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.models import DecisionLineage, Meeting, MinutesItem, User


@pytest.fixture
def db_session():
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        yield db


def _user(db, username: str = "owner") -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(username=username, display_name="周岚", password_hash="x" * 60)
        db.add(user)
        db.flush()
    return user


def _meeting_with_decision(
    db,
    owner: User,
    *,
    title: str,
    decision: str,
    days: int,
    workspace_id: int | None = None,
):
    """An approved meeting whose single decision is ``decision``."""
    from app.infrastructure.search.corpus import rebuild_meeting_corpus
    from app.models import MinutesVersion, TranscriptSegment
    from app.utils import json_dumps

    starts_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=days)
    meeting = Meeting(
        workspace_id=workspace_id if workspace_id is not None else owner.workspace_id,
        title=title,
        starts_at=starts_at,
        owner_id=owner.id,
        participants_json=json_dumps(["周岚"]),
        status="ended",
    )
    db.add(meeting)
    db.flush()
    segment = TranscriptSegment(
        workspace_id=meeting.workspace_id,
        meeting_id=meeting.id,
        version=1,
        is_current=True,
        ordinal=1,
        start_ms=0,
        end_ms=4800,
        speaker_label="speaker-0",
        speaker_name="周岚",
        text=decision,
        evidence_hash="c" * 32,
    )
    db.add(segment)
    db.flush()
    version = MinutesVersion(
        workspace_id=meeting.workspace_id,
        meeting_id=meeting.id,
        version=1,
        status="approved",
        source_digest="d" * 64,
        content_json=json_dumps({
            "summary": decision,
            "decisions": [{
                "text": decision,
                "evidence_segment_ids": [segment.id],
                "needs_confirmation": False,
            }],
        }),
        created_by=owner.id,
    )
    db.add(version)
    db.commit()
    rebuild_meeting_corpus(db, meeting.id, trigger="approve")
    return meeting


def _meeting_with_items(
    db,
    owner: User,
    *,
    title: str,
    decision: str,
    days: int,
    filler: int = 0,
    workspace_id: int | None = None,
):
    """An approved meeting with one decision and ``filler`` extra items.

    The filler items exist for one reason: the minutes item id of the
    decision and the primary key of the lineage row that stands for it
    live in two independent sequences.  A corpus with a single item per
    meeting makes the two coincide, and a test built on such a corpus
    cannot tell a correct implementation from a wrong one.  The filler
    pulls them apart.
    """
    from app.infrastructure.search.corpus import rebuild_meeting_corpus
    from app.models import MinutesVersion, TranscriptSegment
    from app.utils import json_dumps

    starts_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=days)
    meeting = Meeting(
        workspace_id=workspace_id if workspace_id is not None else owner.workspace_id,
        title=title,
        starts_at=starts_at,
        owner_id=owner.id,
        participants_json=json_dumps(["周岚"]),
        status="ended",
    )
    db.add(meeting)
    db.flush()
    segment = TranscriptSegment(
        workspace_id=meeting.workspace_id,
        meeting_id=meeting.id,
        version=1,
        is_current=True,
        ordinal=1,
        start_ms=0,
        end_ms=4800,
        speaker_label="speaker-0",
        speaker_name="周岚",
        text=decision,
        evidence_hash="c" * 32,
    )
    db.add(segment)
    db.flush()

    content: dict = {
        "summary": decision,
        "decisions": [{
            "text": decision,
            "evidence_segment_ids": [segment.id],
            "needs_confirmation": False,
        }],
        "topics": [
            {
                "title": f"议题 {index}",
                "summary": f"第 {index} 个议题的说明。",
                "evidence_segment_ids": [segment.id],
            }
            for index in range(filler)
        ],
    }
    version = MinutesVersion(
        workspace_id=meeting.workspace_id,
        meeting_id=meeting.id,
        version=1,
        status="approved",
        source_digest="d" * 64,
        content_json=json_dumps(content),
        created_by=owner.id,
    )
    db.add(version)
    db.commit()
    rebuild_meeting_corpus(db, meeting.id, trigger="approve")
    return meeting


# ---------------------------------------------------------------------------
# 1. the two id spaces
# ---------------------------------------------------------------------------


def test_the_replacement_is_found_despite_the_two_id_spaces(db_session):
    """``superseded_by_id`` is a lineage id, not a minutes item id.

    The lineage table and the minutes item table have independent
    auto-increment ids, so the two only coincide by accident.  The
    retrieval layer compares the item id of a candidate with the item
    id of the decision that replaced one -- if it compared it with the
    lineage row's primary key instead, the currency of a decision would
    never be detected, and no reranking would happen at all.

    The corpus below is built so that the two id spaces cannot
    coincide: the first meeting carries several items, so the id of
    the decision of the second meeting is far away from the id of the
    lineage row that replaced the first one.
    """
    from app.infrastructure.search.hybrid import _lineage_currency

    owner = _user(db_session)
    first = _meeting_with_items(
        db_session,
        owner,
        title="上次的会",
        decision="先在 A 客户验证权限自检清单。",
        days=-20,
        # Six filler items push the decision's item id away from the
        # lineage row's own id.
        filler=6,
    )
    second = _meeting_with_items(
        db_session, owner, title="这次的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )

    replaced, replacements = _lineage_currency(db_session, owner)

    earlier_item = db_session.scalar(
        select(MinutesItem.id).where(MinutesItem.meeting_id == first.id)
    )
    later_item = db_session.scalar(
        select(MinutesItem.id).where(MinutesItem.meeting_id == second.id)
    )
    assert later_item in replacements, "当前结论必须是取代者"
    assert later_item not in replaced, "当前结论不是历史"
    assert earlier_item in replaced, "旧结论是历史"
    assert earlier_item not in replacements


def test_the_current_decision_is_the_one_that_replaced_another(db_session):
    """The replacement set must name the newer decision, not the older."""
    from app.infrastructure.search.hybrid import _lineage_currency

    owner = _user(db_session)
    _meeting_with_decision(
        db_session, owner, title="上次的会", decision="先在 A 客户验证权限自检清单。", days=-20
    )
    second = _meeting_with_decision(
        db_session, owner, title="这次的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )

    replaced, replacements = _lineage_currency(db_session, owner)
    current_item = db_session.scalar(
        select(MinutesItem.id).where(MinutesItem.meeting_id == second.id)
    )
    assert current_item in replacements, "当前结论必须是取代者"
    assert current_item not in replaced, "当前结论不是历史"


# ---------------------------------------------------------------------------
# 2. the reranker is multiplicative
# ---------------------------------------------------------------------------


def test_the_reranker_scales_with_the_relevance_not_against_it(db_session):
    """The reranker's bonus must be measured against the relevance.

    The fused scores of a reciprocal rank fusion are small and close
    together: the difference between the first document and the tenth
    is about 15% of the best one.  A reranker that *adds* a bonus of a
    fixed size mixes two different scales -- a bonus measured in
    "points of the score" against a score that is a reciprocal rank.
    The comparison then depends on the absolute size of the fused
    scores, not on how relevant the documents are: the same two
    documents would be ordered differently after the fusion happened
    to produce smaller numbers.

    A *factor* has no such problem: the bonus is a percentage of the
    score of each candidate, so it can only reorder candidates whose
    relevance is within that percentage of each other.
    """
    from app.infrastructure.search.hybrid import rerank
    from app.models import SearchChunk

    owner = _user(db_session)
    old_meeting = _meeting_with_decision(
        db_session, owner, title="老会", decision="先在 A 客户验证权限自检清单。", days=-200
    )
    new_meeting = _meeting_with_decision(
        db_session, owner, title="新会", decision="先在 B 客户验证发布流程。", days=-1
    )

    def chunk_of(meeting) -> int:
        item = db_session.scalar(
            select(MinutesItem.id).where(MinutesItem.meeting_id == meeting.id)
        )
        return int(
            db_session.scalar(
                select(SearchChunk.id).where(SearchChunk.minutes_item_id == item)
            )
        )

    relevant = chunk_of(old_meeting)
    recent = chunk_of(new_meeting)

    # The same two documents, two different scales of the fused score.
    # The order they come out in must not depend on the scale.
    small = rerank(
        db_session, owner,
        {relevant: 0.0164, recent: 0.0161},
        {relevant: 3, recent: 3},
        {relevant: old_meeting.id, recent: new_meeting.id},
    )
    large = rerank(
        db_session, owner,
        {relevant: 16.4, recent: 16.1},
        {relevant: 3, recent: 3},
        {relevant: old_meeting.id, recent: new_meeting.id},
    )
    assert [entry[3] for entry in small] == [entry[3] for entry in large], (
        "重排的顺序不得随融合分的绝对大小而改变"
    )

    # And the score of a candidate is proportional to its relevance:
    # multiplying the fused scores multiplies the reranked scores.
    for entry in small:
        twin = next(row for row in large if row[3] == entry[3])
        assert twin[0] == pytest.approx(entry[0] * 1000, rel=1e-6)


def test_a_recent_document_does_not_outrank_a_clearly_more_relevant_one(db_session):
    """Freshness reorders candidates of comparable relevance."""
    from app.infrastructure.search.hybrid import rerank
    from app.models import SearchChunk

    owner = _user(db_session)
    old_meeting = _meeting_with_decision(
        db_session, owner, title="老会", decision="先在 A 客户验证权限自检清单。", days=-200
    )
    new_meeting = _meeting_with_decision(
        db_session, owner, title="新会", decision="先在 B 客户验证发布流程。", days=-1
    )

    def chunk_of(meeting) -> int:
        item = db_session.scalar(
            select(MinutesItem.id).where(MinutesItem.meeting_id == meeting.id)
        )
        return int(
            db_session.scalar(
                select(SearchChunk.id).where(SearchChunk.minutes_item_id == item)
            )
        )

    relevant = chunk_of(old_meeting)
    recent = chunk_of(new_meeting)

    # A relevance gap of the size a real fusion produces between a
    # well-ranked and a far-ranked document (1/61 against 1/70).
    fused = {relevant: 1.0, recent: 0.87}
    ranked = rerank(
        db_session,
        owner,
        fused,
        {relevant: 3, recent: 3},
        {relevant: old_meeting.id, recent: new_meeting.id},
    )
    assert ranked, "重排必须有结果"
    assert ranked[0][3] == relevant, (
        "更新的文档即使更相关也不该仅凭新鲜度就排到更相关的文档之前"
    )


def test_the_reranker_reports_what_it_changed(db_session):
    """The reranker must not silently drop candidates."""
    from app.infrastructure.search.hybrid import rerank

    owner = _user(db_session)
    meeting = _meeting_with_decision(
        db_session, owner, title="唯一的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )
    fused = {1: 0.5, 2: 0.4, 3: 0.3}
    ranked = rerank(db_session, owner, fused, {1: 3, 2: 2, 3: 1},
                    {1: meeting.id, 2: meeting.id, 3: meeting.id})
    assert len(ranked) == len(fused)
    assert [entry[0] for entry in ranked] == sorted(
        (entry[0] for entry in ranked), reverse=True
    )


# ---------------------------------------------------------------------------
# 3. the lineage is a chain
# ---------------------------------------------------------------------------


def test_a_chain_of_three_links_neighbour_to_neighbour(db_session):
    """R1 <- R2 <- R3, not a star.

    The same conclusion restated three times: the newest one replaces
    the wording that was in force (the second one), and the second one
    replaces the first.  The middle one must not stay ``active`` --
    it is history, and a reader must be told so.
    """
    owner = _user(db_session)
    first = _meeting_with_decision(
        db_session, owner, title="第一次评审", decision="蓝鲸的部署方案改为双机房方案。", days=-40
    )
    second = _meeting_with_decision(
        db_session, owner, title="第二次评审", decision="蓝鲸的部署方案改为单机房方案。", days=-20
    )
    third = _meeting_with_decision(
        db_session, owner, title="第三次评审", decision="蓝鲸的部署方案改为混合机房方案。", days=-1
    )

    rows = {
        row.meeting_id: row
        for row in db_session.scalars(
            select(DecisionLineage).where(DecisionLineage.workspace_id == owner.workspace_id)
        )
    }
    assert set(rows) == {first.id, second.id, third.id}

    # The middle one is history, not the current wording.
    assert rows[second.id].status == "superseded"
    assert rows[second.id].superseded_by_id == rows[third.id].id
    # The newest one is current and knows what it replaced.
    assert rows[third.id].status == "active"
    assert rows[third.id].supersedes_id == rows[second.id].id
    # And the oldest one points at the middle one.
    assert rows[first.id].status == "superseded"
    assert rows[first.id].superseded_by_id == rows[second.id].id


def test_a_decision_of_another_project_is_not_the_same_decision(db_session):
    """Two projects with the same topic are two decisions.

    The wording of a decision is often a template: "{项目}的{话题}
    方案改为{选项}".  Two such sentences of *different* projects share
    every token but the project name, so a plain token overlap scores
    them as the same decision.  They are not.
    """
    from app.infrastructure.search.lineage import _is_same_decision, normalize_decision

    mine = normalize_decision("蓝鲸的部署方案改为双机房方案。")
    other_project = normalize_decision("毕方的部署方案改为双机房方案。")
    my_next_round = normalize_decision("蓝鲸的部署方案改为单机房方案。")

    assert _is_same_decision(mine, my_next_round), "同一项目的下一轮是同一条决策"
    assert not _is_same_decision(mine, other_project), "不同项目不是同一条决策"


def test_the_lineage_does_not_cross_the_tenant(db_session):
    """A decision of another workspace is never a candidate."""
    owner = _user(db_session, "owner-a")
    _meeting_with_decision(
        db_session, owner, title="本家的会", decision="先在 A 客户验证权限自检清单。", days=-10
    )
    # The very same wording in another tenant.
    _meeting_with_decision(
        db_session,
        owner,
        title="别家的会",
        decision="先在 A 客户验证权限自检清单。",
        days=-1,
        workspace_id=owner.workspace_id + 1,
    )

    rows = list(
        db_session.scalars(
            select(DecisionLineage).where(DecisionLineage.workspace_id == owner.workspace_id)
        )
    )
    assert len(rows) == 1
    assert rows[0].status == "active", "别家的决策不能取代本家的"


# ---------------------------------------------------------------------------
# 4. the provider and the strategy
# ---------------------------------------------------------------------------


def test_the_offline_provider_cannot_claim_semantics():
    """The offline provider must say what it is.

    A hashed projection of the term vector recognises the same words
    and nothing else.  If it claimed to be semantic, the retrieval
    layer would run a second pass over the corpus for nothing.
    """
    from app.infrastructure.embedding import LocalHashEmbedding, RemoteEmbedding

    assert LocalHashEmbedding.semantic is False
    assert RemoteEmbedding.semantic is True


def test_the_offline_provider_does_not_find_a_paraphrase():
    """The measurement behind the flag: a paraphrase is not a match."""
    from app.infrastructure.embedding import LocalHashEmbedding

    provider = LocalHashEmbedding(128)
    left, right = provider.embed(["灰度发布", "分批放量"])
    similarity = sum(a * b for a, b in zip(left, right))
    assert similarity < 0.2, (
        f"离线嵌入竟然把同义的两句话算得很像（{similarity:.3f}），"
        "它的语义能力被高估了"
    )


def test_the_default_strategy_follows_the_provider(db_session):
    """``auto`` runs the vector channel only where it can help.

    With the offline provider the strategy resolves to the lexical
    channel and the reranker -- the measurement shows the vector
    channel adds nothing there.  With a semantic model it resolves to
    the fusion.
    """
    from app.knowledge import resolve_strategy

    resolved, called = resolve_strategy("auto")
    assert called == "auto"
    assert resolved == "lexical", "离线提供者下默认不应跑没有召回增益的向量通道"

    # An explicit request still reaches the fusion.
    assert resolve_strategy("hybrid") == ("hybrid", "hybrid")
    assert resolve_strategy("bm25") == ("bm25", "bm25")
    assert resolve_strategy("lexical") == ("lexical", "lexical")


def test_an_unknown_strategy_is_refused(db_session):
    from app.knowledge import resolve_strategy

    with pytest.raises(ValueError):
        resolve_strategy("nonsense")


# ---------------------------------------------------------------------------
# 5. the vector channel
# ---------------------------------------------------------------------------


def test_the_vectors_are_stored_with_the_chunk(db_session):
    """Every indexed chunk gets a vector, with the provider's name."""
    from app.infrastructure.embedding import default_provider
    from app.models import SearchVector

    owner = _user(db_session)
    meeting = _meeting_with_decision(
        db_session, owner, title="唯一的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )

    rows = list(
        db_session.scalars(
            select(SearchVector).where(SearchVector.meeting_id == meeting.id)
        )
    )
    assert rows, "语料重建必须同时写下向量"
    provider = default_provider()
    assert all(row.model == provider.name for row in rows)
    assert all(row.workspace_id == owner.workspace_id for row in rows)
    assert all(len(row.vector) == row.dimension * 4 for row in rows)


def test_the_vectors_do_not_cross_the_tenant(db_session):
    """A vector of another workspace is not reachable."""
    from app.models import SearchVector

    owner = _user(db_session)
    meeting = _meeting_with_decision(
        db_session, owner, title="本家的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )
    rows = list(
        db_session.scalars(
            select(SearchVector).where(SearchVector.meeting_id == meeting.id)
        )
    )
    assert rows
    assert all(row.workspace_id == owner.workspace_id for row in rows)


def test_a_rebuild_does_not_leave_two_vectors_behind(db_session):
    """Rebuilding a meeting replaces its vectors instead of adding to them."""
    from app.infrastructure.search.corpus import rebuild_meeting_corpus
    from app.models import SearchVector

    owner = _user(db_session)
    meeting = _meeting_with_decision(
        db_session, owner, title="唯一的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )
    before = len(
        list(db_session.scalars(select(SearchVector).where(SearchVector.meeting_id == meeting.id)))
    )
    rebuild_meeting_corpus(db_session, meeting.id, trigger="approve")
    after = len(
        list(db_session.scalars(select(SearchVector).where(SearchVector.meeting_id == meeting.id)))
    )
    assert after == before, "重建必须先删掉旧向量，不能让同一个块有两个向量"


def test_the_fusion_is_a_weighted_rank_fusion():
    """The fusion combines positions, not scores."""
    from app.infrastructure.search.hybrid import rrf_fuse

    # The item both channels ranked first is the best one.
    fused = rrf_fuse([[1, 2, 3], [1, 2, 3]], k=60, weights=[1.0, 0.45])
    assert max(fused, key=lambda item: fused[item]) == 1

    # A document that only the second channel found still gets a score
    # -- that is the whole point of running a second channel.
    alone = rrf_fuse([[1], [2]], k=60, weights=[1.0, 0.45])
    assert 2 in alone and alone[2] > 0

    # And the weights matter: a heavier second channel moves it.
    heavy = rrf_fuse([[1], [2]], k=60, weights=[0.1, 5.0])
    assert max(heavy, key=lambda item: heavy[item]) == 2


def test_the_fusion_never_invents_a_document():
    """A document neither channel found does not appear."""
    from app.infrastructure.search.hybrid import rrf_fuse

    fused = rrf_fuse([[1, 2], [2, 3]], k=60, weights=[1.0, 0.45])
    assert set(fused) == {1, 2, 3}
    assert 99 not in fused


def test_the_report_says_which_channels_ran(db_session):
    """A ranking nobody can explain is a ranking nobody can trust."""
    from app.knowledge import search_approved_with_report

    owner = _user(db_session)
    _meeting_with_decision(
        db_session, owner, title="唯一的会", decision="先在 A 客户验证权限自检清单。", days=-1
    )
    _hits, report = search_approved_with_report(
        db_session, owner, "权限自检清单", limit=5
    )
    assert report["strategy"]
    assert report["channels"]
    assert "rerank" in report["channels"]
    assert report["embedding_model"]
