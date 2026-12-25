#!/usr/bin/env python3
"""HTML ガイドを検査する。

使い方:
    python check_guide.py <guide.html> [<guide2.html> ...]

検査内容:
    ERROR（直すまで完成としない）
      - テンプレートのプレースホルダー（{{GUIDE_TITLE}} など）が残っている
      - meta charset が UTF-8 でない / h1 が 1 個でない
      - id が重複している / #リンク・url(#id)・aria-labelledby の参照先がない
      - 外部の CSS・JS・画像・フォント・iframe を読み込んでいる（file:// で開けない・オフラインで崩れる）
      - figure に figcaption がない
      - <script> の中に <!-- がある（Teams で共有するとページ全体が白くなる。\\u003c!-- と書く）
    WARN（確認して、意図どおりなら残してよい）
      - 見出しのレベルが飛んでいる / h2 に id がない
      - 図番号（.fig-no）が 図1 から順になっていない
      - SVG の文字が箱からはみ出しそう / viewBox の外に出ている
      - SVG に role="img"・title・max-width がない / viewBox の幅が 920 を超える
      - <pre><code> の中に HTML のタグがある（< のエスケープ漏れ）

終了コード: ERROR が 1 件以上なら 1、それ以外は 0。
標準ライブラリだけで動く。
"""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

MAX_SVG_WIDTH = 920
DEFAULT_FONT = 13.5
SMALL_FONT = 12.0
BOX_PADDING_MIN = 4.0  # 文字と箱の辺の最小の隙間（px）
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
SVG_VOID_LIKE = {
    "rect",
    "path",
    "line",
    "polygon",
    "polyline",
    "circle",
    "ellipse",
    "use",
    "stop",
}


@dataclass
class Node:
    tag: str
    attrs: dict
    line: int
    parent: Node | None = None
    children: list = field(default_factory=list)
    text: str = ""  # 直下のテキスト

    def all_text(self) -> str:
        return self.text + "".join(c.all_text() for c in self.children)

    def classes(self) -> set:
        return set((self.attrs.get("class") or "").split())

    def ancestors(self):
        p = self.parent
        while p is not None:
            yield p
            p = p.parent

    def iter(self):
        yield self
        for c in self.children:
            yield from c.iter()


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, 0)
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(
            tag,
            {k: (v if v is not None else "") for k, v in attrs},
            self.getpos()[0],
            self.stack[-1],
        )
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(
            tag,
            {k: (v if v is not None else "") for k, v in attrs},
            self.getpos()[0],
            self.stack[-1],
        )
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].text += data


class Report:
    def __init__(self):
        self.errors: list[str] = []
        self.warns: list[str] = []

    def error(self, line: int, msg: str):
        self.errors.append(f"ERROR L{line}: {msg}")

    def warn(self, line: int, msg: str):
        self.warns.append(f"WARN  L{line}: {msg}")


def text_width(s: str, font_size: float, bold: bool) -> float:
    w = 0.0
    for ch in s:
        ea = unicodedata.east_asian_width(ch)
        w += font_size if ea in ("W", "F", "A") else font_size * 0.6
    return w * (1.05 if bold else 1.0)


def num(v, default=0.0) -> float:
    try:
        return float(re.sub(r"px$", "", str(v).strip()))
    except (TypeError, ValueError):
        return default


def is_external(url: str) -> bool:
    u = url.strip().lower()
    return u.startswith(("http://", "https://", "//"))


def check(path: Path) -> Report:
    rep = Report()
    raw = path.read_text(encoding="utf-8")
    tb = TreeBuilder()
    tb.feed(raw)
    root = tb.root
    nodes = list(root.iter())

    # --- プレースホルダー ---
    for i, line in enumerate(raw.splitlines(), 1):
        for m in re.finditer(r"\{\{[A-Z][A-Z0-9_]*\}\}", line):
            rep.error(i, f"テンプレートのプレースホルダー {m.group(0)} が残っている")

    # --- 文字コード・h1 ---
    metas = [
        n
        for n in nodes
        if n.tag == "meta"
        and n.attrs.get("charset", "").lower().replace("-", "") == "utf8"
    ]
    if not metas:
        rep.error(1, '<meta charset="UTF-8"> がない')
    h1s = [n for n in nodes if n.tag == "h1"]
    if len(h1s) != 1:
        rep.error(
            h1s[1].line if len(h1s) > 1 else 1,
            f"h1 は 1 個にする（現在 {len(h1s)} 個）",
        )

    # --- id の重複 ---
    ids: dict[str, Node] = {}
    for n in nodes:
        i = n.attrs.get("id")
        if i is None:
            continue
        if i in ids:
            rep.error(n.line, f'id="{i}" が重複している（最初は L{ids[i].line}）')
        else:
            ids[i] = n

    # --- 参照先 ---
    for n in nodes:
        href = n.attrs.get("href", "")
        if (
            n.tag == "a"
            and href.startswith("#")
            and len(href) > 1
            and href[1:] not in ids
        ):
            rep.error(n.line, f"リンク先 {href} の id がない")
        for k, v in n.attrs.items():
            for m in re.finditer(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", v or ""):
                if m.group(1) not in ids:
                    rep.error(n.line, f"{k} が参照する #{m.group(1)} がない")
            if k in ("aria-labelledby", "aria-describedby", "aria-controls"):
                for ref in (v or "").split():
                    if ref not in ids:
                        rep.error(n.line, f'{k} が参照する id="{ref}" がない')

    # --- 外部リソース ---
    for n in nodes:
        t, a = n.tag, n.attrs
        if t == "script" and a.get("src"):
            rep.error(
                n.line,
                f"外部の script を読み込んでいる: {a['src']}（script は HTML に直接書く）",
            )
        if t == "link" and a.get("href"):
            rel = a.get("rel", "").lower()
            if any(
                r in rel for r in ("stylesheet", "preload", "modulepreload", "import")
            ) or is_external(a["href"]):
                rep.error(
                    n.line,
                    f'外部のファイルを読み込んでいる: <link rel="{rel}" href="{a["href"]}">',
                )
        if t in (
            "img",
            "source",
            "video",
            "audio",
            "embed",
            "image",
            "use",
        ) and is_external(
            a.get("src", "") or a.get("href", "") or a.get("xlink:href", "")
        ):
            rep.error(
                n.line,
                f"外部の画像・メディアを読み込んでいる: <{t}>（画像は相対パスか data: URI にする）",
            )
        if t in ("iframe", "object"):
            rep.error(
                n.line,
                f"<{t}> は使わない（外部ページの埋め込みは file:// で表示されないことがある）",
            )
    for n in nodes:
        css = n.text if n.tag == "style" else n.attrs.get("style", "")
        if not css:
            continue
        if re.search(r"@import", css):
            rep.error(n.line, "CSS の @import は使わない")
        for m in re.finditer(r"url\(\s*['\"]?((?:https?:)?//[^)'\"]+)", css):
            rep.error(n.line, f"CSS が外部の URL を読み込んでいる: {m.group(1)}")

    # --- script の中の <!-- ---
    # Teams は script の中の <!-- を HTML のコメントの始まりとして扱い、ページ全体が白くなる。
    # 本文の HTML コメントは問題ないので、script の中だけを検査する。
    for n in nodes:
        if n.tag != "script" or "<!--" not in n.text:
            continue
        for offset, line in enumerate(n.text.split("\n")):
            if "<!--" in line:
                rep.error(
                    n.line + offset,
                    "<script> の中に <!-- がある（Teams で共有するとページ全体が白くなる。"
                    "文字列と正規表現では \\u003c!-- と書く）",
                )

    # --- 見出し ---
    prev = 1
    for n in nodes:
        if n.tag in ("h2", "h3", "h4", "h5", "h6"):
            if any(p.tag in ("details", "aside", "figure") for p in n.ancestors()):
                continue
            lv = int(n.tag[1])
            if lv > prev + 1:
                rep.warn(
                    n.line,
                    f"見出しが h{prev} から h{lv} に飛んでいる: {n.all_text().strip()[:30]}",
                )
            prev = lv
            if lv == 2 and not n.attrs.get("id"):
                rep.warn(
                    n.line,
                    f"h2 に id がない（目次のリンクが不安定になる）: {n.all_text().strip()[:30]}",
                )

    # --- 図 ---
    fig_nos = []
    for n in nodes:
        if n.tag == "figure":
            if not any(c.tag == "figcaption" for c in n.iter()):
                rep.error(n.line, "figure に figcaption がない")
        if n.tag == "span" and "fig-no" in n.classes():
            fig_nos.append(n)
    for idx, n in enumerate(fig_nos, 1):
        t = n.all_text().strip()
        if t != f"図{idx}":
            rep.warn(
                n.line,
                f"図番号が順になっていない: 「{t}」（{idx} 番目の図。図{idx} にする）",
            )

    for svg in (n for n in nodes if n.tag == "svg" and "dg" in n.classes()):
        check_svg(svg, rep)

    # --- コード ---
    for n in nodes:
        if n.tag == "code" and n.parent is not None and n.parent.tag == "pre":
            for c in n.iter():
                if c is not n and c.tag != "span":
                    rep.warn(
                        c.line,
                        f"<pre><code> の中に <{c.tag}> がある。コードの < は &lt; にする",
                    )
                    break

    return rep


def check_svg(svg: Node, rep: Report):
    # HTMLParser は属性名を小文字にする（viewBox → viewbox）
    vb = (svg.attrs.get("viewbox") or "").replace(",", " ").split()
    if len(vb) != 4:
        rep.warn(svg.line, "svg.dg に viewBox がない")
        return
    vx, vy, vw, vh = (num(v) for v in vb)
    if vw > MAX_SVG_WIDTH:
        rep.warn(
            svg.line,
            f"viewBox の幅 {vw:g} が {MAX_SVG_WIDTH} を超えている（縮小表示され、文字が小さくなる）",
        )
    style = svg.attrs.get("style", "")
    m = re.search(r"max-width\s*:\s*([\d.]+)px", style)
    if not m:
        rep.warn(
            svg.line, f"style に max-width:{vw:g}px がない（小さい図が拡大表示される）"
        )
    elif abs(num(m.group(1)) - vw) > 0.5:
        rep.warn(svg.line, f"max-width {m.group(1)}px が viewBox の幅 {vw:g} と違う")
    if svg.attrs.get("role") != "img":
        rep.warn(svg.line, 'svg に role="img" がない')
    if not any(c.tag == "title" for c in svg.children):
        rep.warn(svg.line, "svg の直下に <title> がない")

    boxes = []
    for n in svg.iter():
        if n.tag == "rect" and any(c.startswith("box") for c in n.classes()):
            boxes.append(
                (
                    num(n.attrs.get("x")),
                    num(n.attrs.get("y")),
                    num(n.attrs.get("width")),
                    num(n.attrs.get("height")),
                    n,
                )
            )

    for t in (n for n in svg.iter() if n.tag == "text"):
        spans = [c for c in t.children if c.tag == "tspan" and c.attrs.get("x")]
        targets = [(c, c.all_text()) for c in spans] if spans else [(t, t.all_text())]
        for node, content in targets:
            content = content.strip()
            if not content:
                continue
            check_text(t, node, content, boxes, (vx, vy, vw, vh), rep)


def check_text(
    text_node: Node, pos_node: Node, content: str, boxes, viewbox, rep: Report
):
    cls = text_node.classes() | pos_node.classes()
    x = num(pos_node.attrs.get("x", text_node.attrs.get("x")))
    y = num(pos_node.attrs.get("y", text_node.attrs.get("y")))
    if "font-size" in text_node.attrs:
        fs = num(text_node.attrs["font-size"], DEFAULT_FONT)
    elif cls & {"t-sub", "t-mono"}:
        fs = SMALL_FONT
    else:
        fs = DEFAULT_FONT
    bold = "b" in cls or text_node.attrs.get("font-weight") in ("bold", "600", "700")
    w = text_width(content, fs, bold)
    anchor = text_node.attrs.get("text-anchor") or (
        "middle" if "c" in cls else "end" if "r" in cls else "start"
    )
    left = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
    right = left + w

    inside = [b for b in boxes if b[0] <= x <= b[0] + b[2] and b[1] <= y <= b[1] + b[3]]
    if inside:
        bx, by, bw, bh, bnode = min(inside, key=lambda b: b[2] * b[3])
        if left < bx + BOX_PADDING_MIN or right > bx + bw - BOX_PADDING_MIN:
            need = w + 32
            rep.warn(
                text_node.line,
                f"文字が箱からはみ出しそう: 「{content}」（推定幅 {w:.0f}px、箱の幅 {bw:g}px。"
                f"幅を {int((need + 7) // 8 * 8)}px 以上にするか、文字を短くする）",
            )
        return
    vx, vy, vw, vh = viewbox
    if left < vx or right > vx + vw or y - fs / 2 < vy or y + fs / 2 > vy + vh:
        rep.warn(
            text_node.line,
            f"文字が viewBox の外に出ていそう: 「{content}」（x={x:g}, y={y:g}, 推定幅 {w:.0f}px）",
        )


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    if not argv:
        print(__doc__)
        return 2
    total_errors = 0
    for arg in argv:
        path = Path(arg)
        if not path.is_file():
            print(f"ERROR: ファイルがない: {arg}")
            total_errors += 1
            continue
        rep = check(path)
        print(f"== {path}")
        for line in rep.errors + rep.warns:
            print(line)
        print(f"-- ERROR {len(rep.errors)} 件 / WARN {len(rep.warns)} 件")
        total_errors += len(rep.errors)
    return 1 if total_errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
