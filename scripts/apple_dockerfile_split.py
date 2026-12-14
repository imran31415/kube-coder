#!/usr/bin/env python3
"""Fit a Dockerfile under Apple `container build`'s Dockerfile size cap (#879).

`container build` sends the Dockerfile base64-encoded inside ONE HTTP/2
HEADERS frame (capped at 16384 bytes; apple/container#735, still open). After
base64 + HPACK the raw limit is ~13.8-16.1 KB depending on content, and an
oversized file fails with "Stream unexpectedly closed" or a 16384-byte error.
devlaptop/Dockerfile is ~43 KB, mostly comments.

This writes one or more smaller Dockerfiles that build the same image:

  1. Comments and blank lines are dropped and continuation lines un-indented
     (heredoc bodies are kept byte-for-byte).
  2. If that is still over --max-bytes, the target stage is split into
     chunks. Chunk N starts `FROM <chunk N-1's tag>`, which `container build`
     resolves from the local image store, so image config (ENV, USER,
     WORKDIR, ...) carries over. Each chunk re-declares the stage ARGs it
     uses and includes only the earlier stages it COPYs --from.

Prints one `<tag> <dockerfile>` line per build, in order. The last line is
the requested tag. Build each from the original context directory.

  apple_dockerfile_split.py -f devlaptop/Dockerfile --target runtime \
      -t kube-coder:local -o "$TMPDIR/kc-split"
"""
import argparse
import os
import re
import sys

# Margin under the observed 13.8 KB worst case.
DEFAULT_MAX = 12288

HEREDOC = re.compile(r"<<-?\s*([\"']?)([A-Za-z_][A-Za-z0-9_]*)\1")
FROM_LINE = re.compile(r"^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?\s*$", re.I)
COPY_FROM = re.compile(r"--from=([^\s]+)")
ARG_LINE = re.compile(r"^ARG\s+([A-Za-z_][A-Za-z0-9_]*)", re.I)


def parse(text):
    """-> (syntax_line_or_None, [instruction_text, ...])."""
    lines = text.split("\n")
    syntax = None
    out = []
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        if not s:
            i += 1
            continue
        if s.startswith("#"):
            if syntax is None and not out and re.match(r"#\s*syntax\s*=", s):
                syntax = s
            i += 1
            continue
        # One instruction: its continuation lines (comments inside them are
        # dropped, as Docker does), then any heredoc bodies it opened.
        parts = [raw.rstrip()]
        markers = []
        while True:
            markers += [m.group(2) for m in HEREDOC.finditer(parts[-1])]
            if not parts[-1].endswith("\\"):
                break
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].strip().startswith("#")):
                i += 1
            if i >= len(lines):
                break
            parts.append(" " + lines[i].strip())
        i += 1
        for word in markers:
            while i < len(lines):
                parts.append(lines[i])
                i += 1
                if parts[-1].strip() == word:
                    break
        out.append("\n".join(parts))
    return syntax, out


def stages_of(instrs):
    """-> [{'name', 'from', 'body'}], one per FROM."""
    stages = []
    for ins in instrs:
        first = ins.split("\n", 1)[0]
        m = FROM_LINE.match(first)
        if m:
            stages.append({"name": m.group(2), "from": ins, "base": m.group(1), "body": []})
        elif stages:
            stages[-1]["body"].append(ins)
        else:
            stages.append({"name": None, "from": None, "base": None, "body": [ins]})  # global ARGs
    return stages


def refs(text):
    return set(COPY_FROM.findall(text))


def split_tag(tag):
    slash = tag.rfind("/")
    colon = tag.rfind(":")
    if colon > slash:
        return tag[:colon], tag[colon:]
    return tag, ""


def build_plan(text, target, tag, max_bytes):
    syntax, instrs = parse(text)
    stages = stages_of(instrs)
    globals_ = [s for s in stages if s["from"] is None]
    named = [s for s in stages if s["from"] is not None]
    if not named:
        sys.exit("no FROM in Dockerfile")
    if target:
        idx = next((i for i, s in enumerate(named) if (s["name"] or "").lower() == target.lower()), None)
        if idx is None:
            sys.exit("target stage %r not found" % target)
    else:
        idx = len(named) - 1
    tgt = named[idx]
    earlier = {s["name"].lower(): s for s in named[:idx] if s["name"]}
    head = ([syntax] if syntax else []) + [g for s in globals_ for g in s["body"]]

    def deps(text_):
        """Earlier stages `text_` needs, transitively, in Dockerfile order."""
        need, todo = set(), [r.lower() for r in refs(text_)]
        while todo:
            n = todo.pop()
            if n in earlier and n not in need:
                need.add(n)
                st = earlier[n]
                todo += [r.lower() for r in refs("\n".join(st["body"]))]
                if st["base"].lower() in earlier:
                    todo.append(st["base"].lower())
        return [s for s in named[:idx] if s["name"] and s["name"].lower() in need]

    def render(from_line, carried_args, body):
        body_text = "\n".join(body)
        args = [a for n, a in carried_args if re.search(r"\$\{?%s\b" % re.escape(n), body_text)]
        parts = list(head)
        for st in deps(body_text):
            parts += [st["from"]] + st["body"]
        parts += [from_line] + args + body
        return "\n".join(parts) + "\n"

    def size(t):
        return len(t.encode())

    tgt_name = tgt["name"]
    repo, suffix = split_tag(tag)
    chunks = []  # (from_line, carried_args, body)
    from_line = tgt["from"]
    carried = []  # ARGs declared in earlier chunks, in order
    body = []
    for ins in tgt["body"]:
        if body and size(render(from_line, carried, body + [ins])) > max_bytes:
            chunks.append((from_line, list(carried), body))
            for b in body:
                m = ARG_LINE.match(b)
                if m:
                    carried = [c for c in carried if c[0] != m.group(1)] + [(m.group(1), b)]
            part_tag = "%s-part%d%s" % (repo, len(chunks), suffix)
            from_line = "FROM %s" % part_tag + (" AS %s" % tgt_name if tgt_name else "")
            body = []
        body.append(ins)
    chunks.append((from_line, list(carried), body))

    plan = []
    for n, (fl, ca, bd) in enumerate(chunks, 1):
        t = render(fl, ca, bd)
        if size(t) > max_bytes:
            sys.exit("a single instruction is too large for --max-bytes %d (chunk %d is %d bytes)"
                     % (max_bytes, n, size(t)))
        out_tag = tag if n == len(chunks) else "%s-part%d%s" % (repo, n, suffix)
        plan.append((out_tag, t))
    return plan


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("-f", "--file", required=True)
    ap.add_argument("-t", "--tag", required=True)
    ap.add_argument("--target")
    ap.add_argument("-o", "--outdir", required=True)
    ap.add_argument("--max-bytes", type=int, default=int(os.environ.get("LOCAL_APPLE_MAX_DOCKERFILE", DEFAULT_MAX)))
    a = ap.parse_args()
    with open(a.file) as fh:
        plan = build_plan(fh.read(), a.target, a.tag, a.max_bytes)
    os.makedirs(a.outdir, exist_ok=True)
    for n, (tag, text) in enumerate(plan, 1):
        path = os.path.join(a.outdir, "Dockerfile.%d" % n)
        with open(path, "w") as fh:
            fh.write(text)
        print("%s %s" % (tag, path))


if __name__ == "__main__":
    main()
