"""Read JSON-LD, Microdata and RDFa from HTML into one common shape."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import lxml.html
from extruct.rdfa import RDFaExtractor
from extruct.w3cmicrodata import MicrodataExtractor

from .models import Block

MAX_DEPTH = 60  # real schema is rarely deeper than 8
SCHEMA_PREFIXES = ("https://schema.org/", "http://schema.org/", "schema:")


def short(name: str) -> str:
    """'https://schema.org/Product' becomes 'Product'."""
    for prefix in SCHEMA_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def types_of(node: Any) -> list[str]:
    if not isinstance(node, dict):
        return []
    return [short(t) for t in as_list(node.get("@type")) if isinstance(t, str)]


def text_of(value: Any) -> str:
    """Best plain-text reading of a property value."""
    if isinstance(value, list):
        return text_of(value[0]) if value else ""
    if isinstance(value, dict):
        for key in ("name", "@value", "url", "@id"):
            if value.get(key):
                return text_of(value[key])
        return ""
    return "" if value is None else str(value).strip()


def walk(node: Any, path: str = "") -> Iterator[tuple[str, dict[str, Any], str]]:
    """Yield (path, typed node, parent property) for a node and everything nested in it."""
    if isinstance(node, list):
        for i, item in enumerate(node):
            yield from walk(item, f"{path}[{i}]")
    elif isinstance(node, dict):
        if types_of(node):
            prop = path.rsplit(".", 1)[-1].split("[")[0] if "." in path else ""
            yield path or types_of(node)[0], node, prop
        for key, value in node.items():
            if not key.startswith("@") and isinstance(value, dict | list):
                yield from walk(value, f"{path or (types_of(node) or ['node'])[0]}.{key}")


def _normalise(node: Any) -> Any:
    if isinstance(node, list):
        return [_normalise(n) for n in node]
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key == "@type":
                names = [short(str(t)) for t in as_list(value)]
                out[key] = names[0] if len(names) == 1 else names
            elif key == "@id":
                # One node has one id. Some sites write it as a list.
                found = next((v for v in as_list(value) if isinstance(v, str)), None)
                if found is not None:
                    out[key] = found
            elif key == "@context":
                continue
            else:
                out[short(key)] = _normalise(value)
        return out
    return node


def _top_entities(data: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in as_list(data):
        if not isinstance(item, dict):
            continue
        if "@graph" in item:
            out += _top_entities(item["@graph"])
            if types_of(item):
                out.append({k: v for k, v in item.items() if k != "@graph"})
        else:
            out.append(item)
    return [n for n in (_normalise(e) for e in out) if types_of(n)]


def _resolve_refs(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace {'@id': x} with the node it points to, one level deep, so checks see full data."""
    by_id = {e["@id"]: e for e in entities if isinstance(e.get("@id"), str)}

    def swap(value: Any) -> Any:
        if isinstance(value, list):
            return [swap(v) for v in value]
        if isinstance(value, dict) and set(value) == {"@id"} and (
            isinstance(value["@id"], str) and value["@id"] in by_id
        ):
            return {**by_id[value["@id"]], "@ref": True}
        return value

    return [{k: (v if k.startswith("@") else swap(v)) for k, v in e.items()} for e in entities]


def _microdata_node(item: dict[str, Any]) -> dict[str, Any]:
    node: dict[str, Any] = {}
    names = [short(t) for t in as_list(item.get("type"))]
    if names:
        node["@type"] = names[0] if len(names) == 1 else names
    if item.get("id"):
        node["@id"] = item["id"]
    for key, value in (item.get("properties") or {}).items():
        values = [_microdata_node(v) if isinstance(v, dict) else v for v in as_list(value)]
        node[short(key)] = values[0] if len(values) == 1 else values
    return node


def _rdfa_nodes(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {n.get("@id"): n for n in raw}
    used: set[str] = set()

    def convert(node: dict[str, Any], seen: tuple[str, ...]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if node.get("@type"):
            names = [short(t) for t in as_list(node["@type"])]
            out["@type"] = names[0] if len(names) == 1 else names
        ident = node.get("@id", "")
        if ident and not ident.startswith("_:"):
            out["@id"] = ident
        for key, values in node.items():
            if key.startswith("@") or not key.startswith(SCHEMA_PREFIXES):
                continue
            converted = []
            for v in as_list(values):
                target = v.get("@id") if isinstance(v, dict) else None
                if target in by_id and target not in seen and by_id[target].get("@type"):
                    used.add(target)
                    converted.append(convert(by_id[target], (*seen, target)))
                elif isinstance(v, dict):
                    converted.append(v.get("@value", target))
                else:
                    converted.append(v)
            out[short(key)] = converted[0] if len(converted) == 1 else converted
        return out

    typed = [
        n
        for n in raw
        if any(str(t).startswith(SCHEMA_PREFIXES) for t in as_list(n.get("@type")))
    ]
    nodes = [(n.get("@id"), convert(n, (n.get("@id", ""),))) for n in typed]
    return [node for ident, node in nodes if ident not in used]


def parse_html(html: str) -> lxml.html.HtmlElement:
    parser = lxml.html.HTMLParser(encoding="utf-8")
    doc = lxml.html.document_fromstring((html or "<html></html>").encode("utf-8"), parser=parser)
    _place_streamed(doc)
    return doc


def _place_streamed(doc: lxml.html.HtmlElement) -> None:
    """Put late parts of a React page where they belong.

    React sends slow parts at the end of the page as <div hidden id="S:0">, and a small script
    moves each into the place marked <template id="B:0">. The text is in the page code, so read
    it there without running the script.
    """
    late = [d for d in doc.iter("div") if d.get("hidden") is not None
            and re.fullmatch(r"S:\w+", d.get("id") or "")]
    if not late:
        return
    places = {t.get("id"): t for t in doc.iter("template") if t.get("id")}
    for div in late:
        del div.attrib["hidden"]
        place = places.get("B:" + div.get("id")[2:])
        if place is not None and place.getparent() is not None and div not in place.iterancestors():
            place.addprevious(div)


def _too_deep(data: Any) -> bool:
    layer = [data]
    for _ in range(MAX_DEPTH):
        layer = [v for x in layer if isinstance(x, dict | list)
                 for v in (x.values() if isinstance(x, dict) else x)]
        if not layer:
            return False
    return True


def extract_blocks(html: str, url: str = "https://example.com/") -> list[Block]:
    doc = parse_html(html)
    blocks: list[Block] = []
    scripts = [
        s
        for s in doc.iter("script")
        if (s.get("type") or "").split(";")[0].strip().lower() == "application/ld+json"
    ]
    for i, script in enumerate(scripts):
        raw = (script.text or "").strip()
        try:
            data = json.loads(raw, strict=False)
            if _too_deep(data):
                raise RecursionError
        except RecursionError:
            blocks.append(Block(syntax="json-ld", index=i, line=script.sourceline,
                                error=f"Nested more than {MAX_DEPTH} levels deep, so not read"))
            continue
        except json.JSONDecodeError as exc:
            line = (script.sourceline or 1) + exc.lineno - 1
            error = f"{exc.msg} (line {exc.lineno}, column {exc.colno} of the block)"
            blocks.append(Block(syntax="json-ld", index=i, error=error, line=line))
            continue
        blocks.append(
            Block(
                syntax="json-ld",
                index=i,
                entities=_top_entities(data),
                line=script.sourceline,
            )
        )
    # @id links may point from one script tag to another, so resolve them page-wide.
    good = [b for b in blocks if not b.error]
    merged = _resolve_refs([e for b in good for e in b.entities])
    cursor = 0
    for b in good:
        b.entities = merged[cursor : cursor + len(b.entities)]
        cursor += len(b.entities)

    lowered = html.lower()
    if "itemscope" in lowered:
        for i, item in enumerate(MicrodataExtractor().extract(html, base_url=url)):
            node = _microdata_node(item)
            if types_of(node):
                blocks.append(Block(syntax="microdata", index=i, entities=[node]))
    # RDFa parsing is by far the slowest step, so only run it when RDFa is there.
    if "typeof=" in lowered:
        try:
            nodes = _rdfa_nodes(RDFaExtractor().extract(html, base_url=url))
        except Exception as exc:  # extruct's RDFa support is experimental
            blocks.append(Block(syntax="rdfa", index=0, error=f"RDFa could not be read: {exc}"))
        else:
            blocks += [
                Block(syntax="rdfa", index=i, entities=[n]) for i, n in enumerate(nodes)
            ]
    return blocks


def open_graph(html: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for meta in parse_html(html).iter("meta"):
        name = (meta.get("property") or "").lower()
        if name.startswith(("og:", "product:")) and meta.get("content"):
            out.setdefault(name, meta.get("content").strip())
    return out
