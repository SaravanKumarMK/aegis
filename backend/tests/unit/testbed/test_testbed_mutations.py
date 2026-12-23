"""Mutation operators: every testbed language yields real code changes, and
code operators never touch comments or string literals."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from tb_fakes import SOURCES

from aegis.testbed import mutations
from aegis.testbed.breaker import is_breakable_file
from aegis.testbed.catalog import TESTBEDS
from aegis.testbed.mutations import CODE, candidates, classify

CODE_OPS = {"comparison_flip", "arithmetic_flip", "off_by_one", "removed_check"}


def test_classify_marks_comments_and_strings() -> None:
    text = 'x = 1  # y == 2\ns = "a == b"\n'
    kinds = classify(text, "python")
    assert kinds[text.index("# y")] != CODE
    assert kinds[text.index("a == b")] != CODE
    assert kinds[text.index("x")] == CODE


SAMPLES = {
    "python": (
        "import os\n# if x == None: never\nPORT = os.getenv('APP_PORT')\n"
        "def f(a, b):\n    '''doc == not code'''\n    if a is None:\n        return 0\n"
        "    return a + b * 2\n"
    ),
    "javascript": (
        "// if (a == b) comment\nconst port = process.env.PORT;\n"
        "function f(err, a) {\n  if (err) { return 1; }\n  return a === 3 ? a + 1 : 'x == y';\n}\n"
    ),
    "go": (
        "package main\n// if err != nil comment\nfunc f(a int) (int, error) {\n"
        "\tif v, err := g(); err != nil {\n\t\treturn 0, err\n\t}\n\treturn a * 2, nil\n}\n"
        "type T struct {\n\tName string `json:\"name\"`\n}\n"
    ),
    "csharp": (
        "// if (x == null) comment\nclass C {\n  int F(string s) {\n"
        "    if (s == null) { return 0; }\n    var q = \"SELECT vote FROM votes\";\n"
        "    return s.Length + 1;\n  }\n}\n"
    ),
    "java": (
        "/* if (a > b) block */\nclass A {\n  int f(int[] xs) {\n"
        "    if (xs == null) { return -1; }\n    int port = Integer.parseInt(System.getenv()"
        ".getOrDefault(\"PORT\", \"9555\"));\n    return xs.length > 0 ? xs[0] * 3 : port;\n"
        "  }\n}\n"
    ),
}


@pytest.mark.parametrize("lang", sorted(SAMPLES))
def test_each_language_produces_real_code_changes(lang: str) -> None:
    text = SAMPLES[lang]
    found = candidates(text, lang)
    assert set(found) & CODE_OPS, found
    comment_lines = [ln for ln in text.splitlines() if ln.lstrip().startswith(("//", "#", "/*"))]
    for op, muts in found.items():
        for m in muts:
            mutated = m.apply(text)
            assert mutated != text
            if op in CODE_OPS:
                # Comment lines and docstrings survive every code mutation.
                for line in comment_lines:
                    assert line in mutated.splitlines(), (op, m.description)
                assert "doc == not code" in mutated or lang != "python"
                assert "x == y" in mutated or lang != "javascript"


def test_go_guard_with_init_statement_keeps_the_init() -> None:
    text = SAMPLES["go"]
    muts = candidates(text, "go")["removed_check"]
    assert any("if v, err := g(); false && (err != nil) {" in m.apply(text) for m in muts)


def test_string_operators_target_the_right_literals() -> None:
    py = SAMPLES["python"]
    env = candidates(py, "python")["wrong_env_var"]
    assert env[0].apply(py).count("APPPORT") == 1
    cs = SAMPLES["csharp"]
    q = candidates(cs, "csharp")["bad_query"]
    assert "FROM vote\"" in q[0].apply(cs)
    go = SAMPLES["go"]
    key = candidates(go, "go")["broken_serialisation_key"]
    assert 'json:"Name"' in key[0].apply(go)
    java = SAMPLES["java"]
    port = candidates(java, "java")["wrong_port"]
    assert '"9556"' in port[0].apply(java)


@pytest.mark.parametrize("tb", sorted(TESTBEDS))
def test_every_breakable_service_has_mutable_source(tb: str) -> None:
    spec = TESTBEDS[tb]
    root = SOURCES / spec.source_dirname
    langs = set()
    for svc in spec.breakable:
        assert svc.source_dir
        files = [p for p in (root / svc.source_dir).rglob("*") if p.is_file()]
        rels = ["/".join(p.relative_to(root).parts) for p in files]
        usable = [r for r in rels if is_breakable_file(r, svc)]
        assert usable, svc.name
        changed = 0
        for rel in usable:
            text = (root / rel).read_text(encoding="utf-8")
            m = mutations.choose(text, mutations.LANGUAGE_BY_SUFFIX[Path(rel).suffix],
                                 random.Random(7))
            if m is not None:
                assert m.apply(text) != text
                changed += 1
        assert changed, svc.name
        langs.add(svc.language)
    expected = {"voting": {"python", "javascript", "csharp"},
                "boutique": {"go", "javascript", "python", "java", "csharp"}}[tb]
    assert langs == expected


def test_breakable_files_exclude_tests_generated_and_vendored() -> None:
    spec = TESTBEDS["boutique"]
    cart = spec.service("cartservice")
    front = spec.service("frontend")
    rec = spec.service("recommendationservice")
    assert cart and front and rec
    assert not is_breakable_file("src/cartservice/tests/CartServiceTests.cs", cart)
    assert not is_breakable_file("src/cartservice/src/cartstore/SpannerCartStore.cs", cart)
    assert is_breakable_file("src/cartservice/src/cartstore/RedisCartStore.cs", cart)
    assert not is_breakable_file("src/frontend/money/money_test.go", front)
    assert not is_breakable_file("src/frontend/genproto/demo.pb.go", front)
    assert not is_breakable_file("src/recommendationservice/demo_pb2_grpc.py", rec)
    vote = TESTBEDS["voting"].service("result")
    assert vote
    assert not is_breakable_file("result/views/angular.min.js", vote)
    assert not is_breakable_file("result/views/socket.io.js", vote)
    assert is_breakable_file("result/server.js", vote)
