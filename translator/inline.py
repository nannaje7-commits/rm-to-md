"""Inline closed leaf control flow at direct A64 call sites."""
from collections import Counter

from .ir import number


def leaf_body(region):
    todo, visited, has_return = [region.start], set(), False
    while todo:
        pc = todo.pop()
        if pc in visited:
            continue
        if not region.start <= pc < region.end or len(visited) >= 128:
            return None
        visited.add(pc)
        w = region.words[pc]
        op = region.ops[(pc - region.start) // 4][1]
        if w == 0xd65f03c0:
            has_return = True
            continue
        if (op.stop or isinstance(op.target, str) or w & 0xfc000000 == 0x94000000 or
                any(line.startswith("r30 = ") for line in op.lines)):
            return None
        if op.target is not None:
            todo.append(op.target)
        if op.target is None or op.condition:
            todo.append(pc + 4)
    if has_return:
        return [(pc, region.ops[(pc-region.start)//4][1]) for pc in sorted(visited)]
    return None


def inline_calls(regions, specialized):
    """Bound duplication per caller and keep large leaves for repeated calls."""
    bodies = {r.start: leaf_body(r) for r in regions if r.start not in specialized}
    uses = Counter(op.target for r in regions for pc, op in r.ops
                   if r.words[pc] & 0xfc000000 == 0x94000000)
    result = {}
    for r in regions:
        budget = 384
        for pc, op in r.ops:
            if r.words[pc] & 0xfc000000 != 0x94000000 or pc + 4 >= r.end:
                continue
            body = bodies.get(op.target)
            if not body or len(body) > budget or (len(body) > 24 and uses[op.target] > 8):
                continue
            result[pc] = body
            budget -= len(body)
    return result


def emit_call(site, start, body, ranges):
    # Each copy has its own C labels. Guest ADR/PC and LR keep their A64 values.
    prefix = f"I{site:x}_"
    lines = [f"r30 = {number(site + 4)};", f"goto {prefix}{start:x};"]
    targets = {start} | {op.target for _, op in body if isinstance(op.target, int)}
    targets.update(ranges[pc].exit for pc, _ in body if pc in ranges)
    for pc, op in body:
        if pc in targets:
            lines.append(f"{prefix}{pc:x}:")
        if pc in ranges:
            lines.extend(ranges[pc].emit(prefix))
        if isinstance(op.target, str):  # proven RET X30, unmodified since BL
            lines.append(f"goto L{site+4:x};")
            continue
        lines.extend(["{", *op.lines])
        if op.target is not None:
            jump = f"goto {prefix}{op.target:x};"
            lines.append(f"if ({op.condition}) {jump}" if op.condition else jump)
        lines.append("}")
    return lines
