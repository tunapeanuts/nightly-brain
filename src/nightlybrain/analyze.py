"""AI が選んだリンクから、Leiden 法でグループを作り、前回と対応付ける。AI は呼ばない。

ファイルやネットワークには触れない。入力が同じなら、結果も同じになる。
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import igraph as ig

from .store import NoteRecord

# 前回と今回のグループを同じものとみなす Jaccard 係数の下限。Greene ら（2010）が使った値。
MATCH_THRESHOLD = 0.3
# 名前を保つ Jaccard 係数の下限（仕様 9 節）。これを下回ったら名前を付け直す。
KEEP_NAME_THRESHOLD = 0.7


@dataclass
class Group:
    id: str
    name: str  # AI が付けた名前。まだなら仮の名前（よく出る概念 2 つ）
    center: str  # 結びつきが最も強いメモ
    members: list[str]
    summary: str = ""  # AI が書いた要約
    named: str | None = None  # 名前を付けたプロンプトの版。None なら仮の名前


def build_graph(records: Mapping[str, NoteRecord]) -> tuple[ig.Graph, list[str]]:
    """種類が topic のメモだけでグラフを作る。片方だけが選んだリンクは重み 1、両方なら 2。"""
    paths = sorted(p for p, r in records.items() if r.card.kind == "topic")
    index = {p: i for i, p in enumerate(paths)}
    weight: Counter[tuple[int, int]] = Counter()
    for src, record in records.items():
        if src not in index:
            continue
        for rel in record.related:
            if rel.path in index and rel.path != src:
                a, b = sorted((index[src], index[rel.path]))
                weight[(a, b)] += 1
    edges = sorted(weight)
    graph = ig.Graph(n=len(paths), edges=edges, edge_attrs={"weight": [weight[e] for e in edges]})
    return graph, paths


def graph_hash(records: Mapping[str, NoteRecord], params: Mapping[str, object]) -> str:
    """グラフ（メモ、リンク、重み）と設定の指紋。前回と同じなら、グループも前回のままにする。"""
    graph, paths = build_graph(records)
    data = {"paths": paths, "edges": graph.get_edgelist(), "weights": graph.es["weight"], "params": dict(params)}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def find_clusters(
    records: Mapping[str, NoteRecord],
    *,
    resolution: float,
    seed: int,
    previous: Sequence[Sequence[str]] = (),
) -> list[list[str]]:
    """まとまりを探す。各まとまりは、結びつきの強い順に並べたパスの列（先頭が中心）。大きい順に返す。

    previous（前回のグループのメンバー）があれば、Leiden 法の初期値に使って揺れを抑える。
    前回どのグループにも入っていないメモは、1 件だけのまとまりから始める。
    """
    graph, paths = build_graph(records)
    if graph.vcount() == 0:
        return []
    initial = None
    if previous:
        label = {p: i for i, members in enumerate(previous) for p in members}
        initial = [label.get(p, len(previous) + i) for i, p in enumerate(paths)]
    random.seed(seed)  # python-igraph は Python の random を乱数源に使う
    clusters = graph.community_leiden(
        objective_function="modularity",
        weights="weight",
        resolution=resolution,
        n_iterations=-1,
        initial_membership=initial,
    )
    strength = graph.strength(weights="weight")
    found = [[paths[v] for v in sorted(members, key=lambda v: (-strength[v], paths[v]))] for members in clusters]
    found.sort(key=lambda c: (-len(c), c[0]))
    return found


def top_concepts(members: Sequence[str], records: Mapping[str, NoteRecord], n: int) -> list[str]:
    concepts = Counter(c for p in members if p in records for c in records[p].card.concepts)
    return [c for c, _ in sorted(concepts.items(), key=lambda x: (-x[1], x[0]))[:n]]


def provisional_name(members: Sequence[str], records: Mapping[str, NoteRecord]) -> str:
    """AI が名前を付けるまでの仮の名前。"""
    return " / ".join(top_concepts(members, records, 2))


def rank_members(members: Sequence[str], records: Mapping[str, NoteRecord]) -> list[str]:
    """メモを、結びつきの強い順（重み付きの次数の大きい順）に並べる。"""
    graph, paths = build_graph(records)
    strength = dict(zip(paths, graph.strength(weights="weight"), strict=True))
    return sorted(members, key=lambda p: (-strength.get(p, 0), p))


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 1.0


def track_groups(
    previous: list[Group],
    clusters: list[list[str]],
    records: Mapping[str, NoteRecord],
    next_id: int,
) -> tuple[list[Group], list[dict], int]:
    """今回のまとまりを前回のグループと対応付け、ID を引き継ぐ。グループの変化のイベントも返す。

    Jaccard 係数が MATCH_THRESHOLD 以上の組を対応とみなし、係数の大きい組から順に ID を引き継ぐ。
    引き継げなかったまとまりには、使ったことのない ID を振る（next_id から）。
    イベントの定義は Greene ら（2010）に合わせる。1 つのグループが 2 つ以上と対応すれば SPLIT、
    2 つ以上が 1 つと対応すれば MERGED、対応がなければ CREATED か REMOVED。
    """
    prev_sets = {g.id: set(g.members) for g in previous}
    prev_by_id = {g.id: g for g in previous}
    cur_sets = [set(c) for c in clusters]
    matches = [
        (j, g.id, i)
        for g in previous
        for i, s in enumerate(cur_sets)
        if (j := jaccard(prev_sets[g.id], s)) >= MATCH_THRESHOLD
    ]

    assigned: dict[int, str] = {}
    for _j, gid, i in sorted(matches, key=lambda m: (-m[0], m[1], m[2])):
        if i not in assigned and gid not in assigned.values():
            assigned[i] = gid
    for i in range(len(clusters)):
        if i not in assigned:
            assigned[i] = f"g{next_id:03d}"
            next_id += 1

    groups = []
    for i, ordered in enumerate(clusters):
        gid = assigned[i]
        old = prev_by_id.get(gid)
        keep = old is not None and jaccard(prev_sets[gid], cur_sets[i]) >= KEEP_NAME_THRESHOLD
        if old is not None and keep:
            groups.append(Group(gid, old.name, ordered[0], sorted(ordered), old.summary, old.named))
        else:  # 新しいグループと、大きく変わったグループは、名前を付け直す
            groups.append(Group(gid, provisional_name(ordered, records), ordered[0], sorted(ordered)))
    groups.sort(key=lambda g: g.id)

    by_cur = {i: sorted(gid for _j, gid, i2 in matches if i2 == i) for i in range(len(clusters))}
    by_prev = {g.id: sorted(i for _j, gid, i in matches if gid == g.id) for g in previous}

    def brief(gid: str, members: set[str] | list[str], name: str) -> dict:
        return {"group": gid, "name": name, "size": len(members)}

    def overlap(members: set[str], others: Mapping[str, set[str]]) -> dict[str, int]:
        counts = {gid: len(members & s) for gid, s in others.items()}
        return {gid: n for gid, n in sorted(counts.items()) if n}

    cur_named = {g.id: g for g in groups}
    cur_id_sets = {assigned[i]: cur_sets[i] for i in range(len(clusters))}
    events: list[dict] = []
    for gid, idx in sorted(by_prev.items()):
        old = prev_by_id[gid]
        if len(idx) >= 2:
            into = [brief(assigned[i], cur_sets[i], cur_named[assigned[i]].name) for i in idx]
            events.append({"type": "SPLIT", **brief(gid, old.members, old.name), "into": into})
        elif not idx:
            events.append(
                {
                    "type": "REMOVED",
                    **brief(gid, old.members, old.name),
                    "destinations": overlap(prev_sets[gid], cur_id_sets),
                }
            )
    for i in range(len(clusters)):
        gid = assigned[i]
        g = cur_named[gid]
        sources = by_cur[i]
        if len(sources) >= 2:
            origin = [brief(s, prev_sets[s], prev_by_id[s].name) for s in sources]
            events.append({"type": "MERGED", **brief(gid, g.members, g.name), "from": origin})
        elif not sources:
            events.append(
                {"type": "CREATED", **brief(gid, g.members, g.name), "sources": overlap(cur_sets[i], prev_sets)}
            )
        elif gid in prev_sets and len(by_prev[gid]) == 1 and cur_sets[i] != prev_sets[gid]:
            events.append({
                "type": "UPDATED",
                **brief(gid, g.members, g.name),
                "previous_name": prev_by_id[gid].name,
                "added": sorted(cur_sets[i] - prev_sets[gid]),
                "removed": sorted(prev_sets[gid] - cur_sets[i]),
            })  # fmt: skip
    return groups, events, next_id


def link_pairs(records: Mapping[str, NoteRecord]) -> dict[tuple[str, str], str]:
    """AI が選んだリンクを、向きのない組にする。値は理由（両方が選んでいれば、パス順で先のメモの理由）。"""
    pairs: dict[tuple[str, str], str] = {}
    for src in sorted(records):
        for rel in records[src].related:
            a, b = sorted((src, rel.path))
            pairs.setdefault((a, b), rel.reason)
    return pairs


def diff_links(before: Mapping[tuple[str, str], str], after: Mapping[tuple[str, str], str]) -> list[dict]:
    added = [
        {"type": "LINK_ADDED", "a": a, "b": b, "reason": after[(a, b)]} for a, b in sorted(after.keys() - before.keys())
    ]
    removed = [{"type": "LINK_REMOVED", "a": a, "b": b} for a, b in sorted(before.keys() - after.keys())]
    return added + removed
