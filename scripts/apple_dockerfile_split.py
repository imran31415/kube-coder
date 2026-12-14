#!/usr/bin/env python3
"""Fit a Dockerfile under Apple `container build`'s Dockerfile size cap (#879).

`container build` sends the Dockerfile base64-encoded inside ONE HTTP/2
HEADERS frame (capped at 16384 bytes; apple/container#735, still open). After
base64 + HPACK the raw limit is ~13.8-16.1 KB depending on content, and an
oversized file fails with "Stream unexpectedly closed" or a 16384-byte error.
devlaptop/Dockerfile is ~48 KB, mostly comments.

This writes one or more smaller Dockerfiles that build the same image:

  1. Comments and blank lines are dropped and continuation lines un-indented
     (heredoc bodies are kept byte-for-byte).
  2. The target stage and the chain of stages it is built FROM (e.g.
     core-base -> full-base -> runtime -> full) are built in order, each
     split into chunks of at most --max-bytes. A chunk starts `FROM <the
     previous chunk's tag>`, which `container build` resolves from the local
     image store, so image config (ENV, USER, WORKDIR, ...) carries over.
     A new stage starts a new chunk, so ARG scope matches Docker's (per
     stage); within a stage each chunk re-declares the ARGs it uses.
     `COPY --from=<chain stage already built>` points at that stage's tag;
     any other `--from` stage is included in the chunk that needs it.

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
    by_name = {s["name"].lower(): (i, s) for i, s in enumerate(named) if s["name"]}

    # The FROM chain, root first: target, its base if that is a stage, ...
    chain = [idx]
    while named[chain[0]]["base"].lower() in by_name and by_name[named[chain[0]]["base"].lower()][0] < chain[0]:
        chain.insert(0, by_name[named[chain[0]]["base"].lower()][0])
    chain_names = {(named[i]["name"] or "").lower() for i in chain}
    head = ([syntax] if syntax else []) + [g for s in globals_ for g in s["body"]]
    repo, suffix = split_tag(tag)
    built = {}  # chain stage name (lower) -> tag of its last chunk

    def from_ref(name):
        return built.get(name.lower(), name)

    def rewrite(ins):
        """COPY --from=<built chain stage> -> --from=<its tag>."""
        return COPY_FROM.sub(lambda m: "--from=" + from_ref(m.group(1)), ins)

    def deps(text_, before):
        """Non-chain stages `text_` needs (transitively), in Dockerfile order."""
        need, todo = set(), [r.lower() for r in refs(text_)]
        while todo:
            n = todo.pop()
            if n in by_name and n not in need and n not in chain_names and by_name[n][0] < before:
                need.add(n)
                st = by_name[n][1]
                todo += [r.lower() for r in refs("\n".join(st["body"]))]
                todo.append(st["base"].lower())
        out = []
        for i, st in enumerate(named[:before]):
            if st["name"] and st["name"].lower() in need:
                fl = st["from"]
                if st["base"].lower() in chain_names:  # FROM <chain stage>
                    fl = re.sub(r"(^FROM\s+(?:--platform=\S+\s+)?)\S+", lambda m: m.group(1) + from_ref(st["base"]), fl, count=1, flags=re.I)
                out += [fl] + [rewrite(b) for b in st["body"]]
        return out

    def render(from_line, carried_args, body, before):
        body_text = "\n".join(body)
        args = [a for n, a in carried_args if re.search(r"\$\{?%s\b" % re.escape(n), body_text)]
        return "\n".join(list(head) + deps(body_text, before) + [from_line] + args + body) + "\n"

    def size(t):
        return len(t.encode())

    plan = []  # (tag, text) without final-tag fix-up
    for ci, si in enumerate(chain):
        st = named[si]
        name = st["name"]
        as_ = (" AS %s" % name) if name else ""
        if ci == 0:
            from_line = st["from"]
        else:
            from_line = "FROM %s%s" % (plan[-1][0], as_)
        carried, body = [], []
        body_src = [rewrite(b) for b in st["body"]]

        def close(fl, ca, bd):
            t = render(fl, ca, bd, si)
            if size(t) > max_bytes:
                sys.exit("a single instruction is too large for --max-bytes %d (stage %s is %d bytes)"
                         % (max_bytes, name, size(t)))
            plan.append(("%s-part%d%s" % (repo, len(plan) + 1, suffix), t))

        for ins in body_src:
            if body and size(render(from_line, carried, body + [ins], si)) > max_bytes:
                close(from_line, list(carried), body)
                for b in body:
                    m = ARG_LINE.match(b)
                    if m:
                        carried = [c for c in carried if c[0] != m.group(1)] + [(m.group(1), b)]
                from_line = "FROM %s%s" % (plan[-1][0], as_)
                body = []
            body.append(ins)
        close(from_line, list(carried), body)
        if name:
            built[name.lower()] = plan[-1][0]
    last_tag, last_text = plan[-1]
    plan[-1] = (tag, last_text)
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
