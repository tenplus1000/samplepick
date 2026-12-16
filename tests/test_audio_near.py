"""The local audio index (clap_index) joined to the text search: no model, no judge, no money."""
import json
from pathlib import Path

import numpy as np
import pytest

import clap_index
import samplepick as sp
import sample_judge
import server

# 6 samples: three 808s in pack A (the reference is a0), two 808s in pack B, one 808 that the words miss
ROWS = [("a0_808_clean", "A", [1, 0, 0]), ("a1_808_dirty", "A", [0.9, 0.1, 0]), ("a2_808_long", "A", [0.2, 1, 0]),
        ("b0_808_clean", "B", [0.95, 0.05, 0]), ("b1_808_boom", "B", [0, 0, 1]), ("c0_sub_thing", "C", [0.97, 0, 0.1])]


@pytest.fixture
def lib(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    rows = []
    for name, pack, _ in ROWS:
        (lib / f"{name}.wav").write_bytes(b"RIFF" + name.encode())
        rows.append({"path": str(lib / f"{name}.wav"), "library": str(lib), "kind": "sample", "type": "oneshot",
                     "key": None, "bpm": None, "sec": 1.0, "tags": ["808"] if "808" in name else ["bass"],
                     "pack": pack, "tier": "local"})
    rows.append({"path": str(lib / "loop_808.wav"), "library": str(lib), "kind": "sample", "type": "loop",
                 "key": None, "bpm": 140, "sec": 8.0, "tags": ["808"], "pack": "D", "tier": "local"})
    (lib / "loop_808.wav").write_bytes(b"RIFFloop")
    (lib / "index.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(sp, "DATA", lib)
    monkeypatch.setattr(sp, "ROOT", tmp_path / "picks")
    monkeypatch.setattr(sp, "to_win", lambda p: "W:" + str(p))
    monkeypatch.setattr(clap_index, "_CACHE", {"key": None, "paths": [], "vecs": None, "sig": {}, "pos": {}})
    sp._INDEX["key"] = None
    asked = []

    def judge(q, scope, options=None):
        """The real candidate pool, ranked by name (a stand-in for the paid judge)."""
        pool = sample_judge.candidates(lib, scope)
        asked.append((q, scope, pool))
        return {"asked": len(pool), "cost": 0, "top": [
            {"score": 0.5, "path": s["path"], "about": sample_judge.line(s),
             "facts": {"name": Path(s["path"]).stem, "type": s["type"], "pack": s["pack"],
                       **({"near": s["near"]} if s.get("near") is not None else {})}}
            for s in sorted(pool, key=lambda s: s["path"])]}
    monkeypatch.setattr(sp, "judge_ask", judge)
    return lib, asked


def write_index(view, which=None, sig_ok=True):
    d = clap_index.index_dir()
    d.mkdir(parents=True, exist_ok=True)
    rows = [r for r in ROWS if which is None or r[0] in which]
    paths = [str(view / f"{n}.wav") for n, _, _ in rows]
    vecs = np.array([np.array(v, np.float32) / np.linalg.norm(v) for _, _, v in rows], np.float32)
    sigs = [clap_index._sig(view / p) if sig_ok else "0:0" for p in paths]
    np.savez(d / f"part-{len(list(d.glob('*.npz'))):04d}.npz", paths=np.array(paths), sigs=np.array(sigs), vecs=vecs)


def test_like_item_other_packs(lib):
    view, asked = lib
    write_index(view)
    sp.ask("Is #{n} an 808?", type="oneshot", words=["808"])  # the list: a0 a1 a2 b0 b1 (c0 has no "808")
    a0 = next(i["n"] for i in sp.list_items() if i["name"] == "a0_808_clean")
    r = sp.ask("Does #{n} sound like the reference?", type="oneshot", like_items=[a0], other_packs=True)
    q, scope, pool = asked[-1]
    assert "Reference sample(s): " in q and "a0 808 clean" in q
    assert scope["skip_packs"] == ["A"]
    names = {Path(s["path"]).stem for s in pool}
    # audio neighbours from other packs only, the word-less c0 included, the loop left out by type
    assert names == {"b0_808_clean", "b1_808_boom", "c0_sub_thing"}
    assert r["near"] == 3 and r["skip_packs"] == ["A"] and "Audio index" in r["audio_note"]
    by = {i["name"]: i for i in r["items"]}
    assert by["c0_sub_thing"]["facts"]["near"] > by["b1_808_boom"]["facts"]["near"]
    assert "audio similarity to the reference" in by["b0_808_clean"]["about"]


def test_words_and_audio_merge(lib):
    view, asked = lib
    write_index(view)
    sp.ask("808?", type="oneshot", words=["808"])
    a0 = next(i["n"] for i in sp.list_items() if i["name"] == "a0_808_clean")
    r = sp.ask("like it?", type="oneshot", words=["808"], like_items=[a0])
    pool = {Path(s["path"]).stem for s in asked[-1][2]}
    # every 808 by name plus c0 by sound; the reference itself is a candidate of the words but never listed
    assert pool == {"a0_808_clean", "a1_808_dirty", "a2_808_long", "b0_808_clean", "b1_808_boom", "c0_sub_thing"}
    assert "a0_808_clean" not in [i["name"] for i in r["items"]] and len(r["items"]) == 5


def test_exclude_packs_without_index(lib):
    """No audio index at all: the old text flow, with packs still left out."""
    view, asked = lib
    sp.ask("808?", type="oneshot", words=["808"])
    a0 = next(i["n"] for i in sp.list_items() if i["name"] == "a0_808_clean")
    r = sp.ask("like it?", type="oneshot", words=["808"], like_items=[a0], other_packs=True, exclude_packs=["B"])
    q, scope, pool = asked[-1]
    assert "near" not in scope and scope["skip_packs"] == ["B", "A"]
    assert pool == []
    assert "Empty" in r["audio_note"]
    r = sp.ask("like it?", type="oneshot", words=["808"], like_items=[a0], other_packs=True)
    assert {Path(s["path"]).stem for s in asked[-1][2]} == {"b0_808_clean", "b1_808_boom"}


def test_model_unavailable_falls_back(lib, monkeypatch):
    view, asked = lib
    write_index(view, which={"b0_808_clean"})  # the reference a0 is not indexed: its file must be embedded
    monkeypatch.setattr(clap_index, "PYTHON", Path("/nonexistent/python"))
    sp.ask("808?", type="oneshot", words=["808"])
    a0 = next(i["n"] for i in sp.list_items() if i["name"] == "a0_808_clean")
    r = sp.ask("like?", type="oneshot", words=["808"], like_items=[a0], sound="clean dark 808")
    assert "near" not in asked[-1][1] and "unavailable" in r["audio_note"]
    assert len(asked[-1][2]) == 5  # the text candidates as before


def test_reference_embedded_on_the_fly(lib, monkeypatch):
    view, asked = lib
    write_index(view, which={"b0_808_clean", "b1_808_boom", "c0_sub_thing"})
    got = []

    def fake_embed(texts=(), files=()):
        got.append((list(texts), list(files)))
        return {"text": [[0, 0, 1]] if texts else [], "files": {f: [1, 0, 0] for f in files}, "errors": {}}
    monkeypatch.setattr(clap_index, "embed_query", fake_embed)
    sp.ask("808?", type="oneshot", words=["808"])
    a0 = next(i["n"] for i in sp.list_items() if i["name"] == "a0_808_clean")
    sp.ask("like?", type="oneshot", like_items=[a0])
    assert got[-1][1][0].endswith("a0_808_clean.wav")
    assert set(asked[-1][1]["near"]) == {str(view / "b0_808_clean.wav"), str(view / "b1_808_boom.wav"),
                                         str(view / "c0_sub_thing.wav")}
    sp.ask("boomy?", type="oneshot", sound="boomy 808")  # text only, through the same index
    assert got[-1][0] == ["boomy 808"]
    near = asked[-1][1]["near"]
    assert max(near, key=near.get).endswith("b1_808_boom.wav")


def test_index_parts_newest_wins_and_todo(lib, monkeypatch):
    view, _ = lib
    write_index(view, which={"a0_808_clean"}, sig_ok=False)  # stale signature
    write_index(view, which={"b0_808_clean"})
    assert clap_index.size() == 2
    todo = [p for p, _ in clap_index.todo({"type": "oneshot", "words": ["808"]}, False, 50)]
    assert str(view / "a0_808_clean.wav") in todo  # changed since it was embedded
    assert str(view / "b0_808_clean.wav") not in todo
    assert str(view / "c0_sub_thing.wav") not in todo  # outside the scope


def test_build_writes_parts_and_skips_failures(lib, monkeypatch):
    view, _ = lib

    def fake_files(files):
        return ([(i, np.array([1, 0, 0], np.float32)) for i, f in enumerate(files) if "boom" not in f.name],
                {i: "bad" for i, f in enumerate(files) if "boom" in f.name})
    monkeypatch.setattr(clap_index, "embed_files", fake_files)
    r = clap_index.build({"type": "oneshot", "words": ["808"]}, False, 50, chunk=2, log=lambda *a: None)
    assert r["indexed"] == 4 and r["failed"] == 1 and r["total"] == 4
    assert len(list(clap_index.index_dir().glob("part-*.npz"))) == 2  # the third chunk failed whole: no part
    r = clap_index.build({"type": "oneshot", "words": ["808"]}, False, 50, log=lambda *a: None)
    assert r["indexed"] == 0 and r["failed"] == 0  # done ones and the failed one are skipped next time


def test_server_action_passes_audio_fields(lib, monkeypatch):
    view, asked = lib
    write_index(view)
    sp.ask("808?", type="oneshot", words=["808"])
    a0 = next(i["n"] for i in sp.list_items() if i["name"] == "a0_808_clean")
    lines, did, shows = server.run_actions([{"do": "ask", "question": "like #{n}?", "slot": "808", "type": "oneshot",
                                             "like_items": a0, "other_packs": True, "exclude_packs": "C"}])
    assert did and "excluded packs: C, A" in lines[0] and "Audio index" in lines[0]
    assert any("audio similarity" in ln for ln in lines[1:])
    assert {Path(s["path"]).stem for s in asked[-1][2]} == {"b0_808_clean", "b1_808_boom"}


def test_text_scope_unchanged(lib):
    """Without near/skip_packs: same pool, same lines as before."""
    view, _ = lib
    pool = sample_judge.candidates(view, {"type": "oneshot", "words": ["808"]})
    assert len(pool) == 5 and all("near" not in s for s in pool)
    assert "audio similarity" not in sample_judge.line(pool[0])


def test_near_caps_one_pack():
    clap_index._CACHE.update(key=("x",), paths=[f"p{i}" for i in range(6)],
                             vecs=np.eye(3, dtype=np.float32)[[0, 0, 0, 0, 1, 2]], sig={}, pos={})
    import unittest.mock as um
    with um.patch.object(clap_index, "_parts", lambda: []), um.patch.object(clap_index, "_CACHE", clap_index._CACHE):
        clap_index._CACHE["key"] = ()
        got = clap_index.near([1, 0, 0], 4, group=lambda p: "A" if p in ("p0", "p1", "p2", "p3") else p, per_group=2)
    assert [p for p, _ in got][:2] == ["p0", "p1"] and len(got) == 4 and "p2" not in dict(got)
