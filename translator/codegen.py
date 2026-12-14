"""Partition the guest CFG, solve flag liveness and emit native-compilable regions."""
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
import re
import struct

from .decode import decode
from .ir import number, put, reg
from .predicate import predicated_paths
from .ranges import range_loops
from .inline import inline_calls, emit_call
from .linear import JumpTables, linear_loops

STATE = re.compile(r"\b(r\d+|q\d+|nf|zf|cf|vf|reservation|tls)\b")
FLAG = re.compile(r"\b(nf|zf|cf|vf)\b")
FLAG_WRITE = re.compile(r"^(nf|zf|cf|vf) = (.*);$")
ALL_FLAGS = frozenset(("nf", "zf", "cf", "vf"))


def field(token):
    if token[0] in "rq" and token[1:].isdigit():
        array = "x" if token[0] == "r" else "v"
        return f"s->{array}[{token[1:]}]"
    return "s->" + token


def state_code(line):
    return STATE.sub(lambda m: field(m.group()), line)


def flag_liveness(ops):
    """Live-out for each word. Every indirect edge can observe the complete NZCV."""
    count = len(ops)
    first = ops[0][0]
    reads, kills, edges = [], [], []
    for pc, op in ops:
        used, defined = set(FLAG.findall(op.condition or "")), set()
        for line in op.lines:
            match = FLAG_WRITE.match(line)
            if match:
                defined.add(match[1])
                used.update(FLAG.findall(match[2]))
            else:
                used.update(FLAG.findall(line))
        reads.append(used)
        kills.append(defined)
        exits = []
        if op.target is not None:
            exits.append(op.target)
        if not op.stop and (op.target is None or op.condition):
            exits.append(pc + 4)
        edges.append([(addr - first) // 4 if isinstance(addr, int) and first <= addr < first + count * 4
                      else count for addr in exits])
    live = [set() for _ in ops] + [ALL_FLAGS]
    while True:
        changed = False
        for i in reversed(range(count)):
            out = set().union(*(live[j] for j in edges[i]))
            value = reads[i] | (out - kills[i])
            if value != live[i]:
                live[i] = value
                changed = True
        if not changed:
            return [set().union(*(live[j] for j in edge)) for edge in edges]


@dataclass
class Region:
    ops: list
    entries: set
    labels: set
    words: dict

    @property
    def start(self):
        return self.ops[0][0]

    @property
    def end(self):
        return self.ops[-1][0] + 4

    @property
    def name(self):
        return f"region_{self.start:x}"

    def emit(self, jumps, predicated, extra_labels, inlined, ranges):
        cold = []
        fast = []
        seed = []
        live_out = flag_liveness(self.ops)
        labels = self.labels | extra_labels | {ranges[pc].exit for pc, _ in self.ops if pc in ranges}
        skip = set()
        for (pc, op), live in zip(self.ops, live_out):
            label = f"L{pc:x}"
            if pc in labels:
                fast.append(f"{label}:")
            if pc in self.entries:
                seed.append(f"case {number(pc)}: goto {label};")
            if pc in ranges:
                fast.extend(ranges[pc].emit("L"))
            fast.extend(jumps.get(pc, ()))
            fast.extend(predicated.get(pc, ()))
            if inlined and pc in inlined:
                fast.extend(emit_call(pc, op.target, inlined[pc], ranges))
            fast.append("{")
            lines = op.lines
            word = self.words[pc]
            # RBIT; CLZ is the base A64 spelling of CTZ. A computed entry into
            # the second word still uses its ordinary CLZ in the cold suffix.
            if (word & 0x7ffffc00 == 0x5ac00000 and pc + 4 < self.end and
                    pc + 4 not in labels and word & 31 != 31):
                rd = word & 31
                width = 64 if word >> 31 else 32
                clz = (word & 0x80000000) | 0x5ac01000 | rd << 5 | rd
                if self.words[pc + 4] == clz:
                    lines = (put(rd, width, f"ctz{width}({reg((word >> 5) & 31, width)})"),)
                    skip.add(pc + 4)
            for line in (() if pc in skip else lines):
                flag = FLAG_WRITE.match(line)
                if not flag or flag[1] in live:
                    fast.append(line)
            if op.target is not None:
                if isinstance(op.target, int) and self.start <= op.target < self.end:
                    jump = f"goto L{op.target:x};"
                else:
                    target = number(op.target) if isinstance(op.target, int) else op.target
                    jump = f"{{ next = {target}; goto leave; }}"
                fast.append(f"if ({op.condition}) {jump}" if op.condition else jump)
            fast.append("}")

            # Arbitrary indirect entries get a separate CFG. Its extra entry
            # edges must not inhibit loop optimization on the ordinary path.
            if pc in labels:
                cold.append(f"C{pc:x}:")
            if pc in self.entries:
                cold.append(f"return {number(pc)};")
            else:
                cold.append(f"case {number(pc)}: {{")
                cold.extend(state_code(line) for line in op.lines)
                if op.target is not None:
                    target = number(op.target) if isinstance(op.target, int) else op.target
                    condition = f"if ({state_code(op.condition)}) " if op.condition else ""
                    if isinstance(op.target, int) and self.start <= op.target < self.end:
                        cold.append(f"{condition}goto C{op.target:x};")
                    else:
                        cold.append(f"{condition}return {target};")
                if pc + 4 in self.entries or pc + 4 == self.end:
                    cold.append(f"return {number(pc + 4)};")
                cold.append("}")
        tokens = sorted(set(STATE.findall("\n".join(fast))))
        signature = "(State *restrict s, u8 *restrict mem, u64 pc)"
        result = []
        fallback = "bad_target(pc);"
        if cold:
            result.extend([f"static __attribute__((noinline,cold)) u64 cold_{self.name}{signature} {{",
                           "switch (pc) {", *cold, "default: bad_target(pc);", "}", "}"])
            fallback = f"return cold_{self.name}(s, mem, pc);"
        result.append(f"u64 {self.name}{signature} {{")
        for token in tokens:
            typ = "u128" if token.startswith("q") else "bool" if token in ALL_FLAGS else "u64"
            result.append(f"{typ} {token} = {field(token)};")
        result.extend(["u64 next;", "switch (pc) {", *seed, f"default: {fallback}", "}", *fast,
                       f"next = {number(self.end)};", "leave:"])
        result.extend(f"{field(token)} = {token};" for token in tokens)
        result.extend(["return next;", "}"])
        return "\n".join(result)


def partition(elf, mode):
    words = list(elf.code())
    raw = dict(words)
    ops = [(pc, decode(pc, word)) for pc, word in words]
    leaders = {elf.entry}
    cuts = set()
    for (pc, word), (_, op) in zip(words, ops):
        if isinstance(op.target, int):
            leaders.add(op.target)
        if word == 0xd4000001 or word & 0xfc000000 == 0x94000000 or word & 0xfffffc1f == 0xd63f0000:
            leaders.add(pc + 4)
        if op.stop or op.target is not None:
            cuts.add(pc + 4)
    if mode == "block":
        cuts |= leaders
    # Calls give reliable partitions even without symbol metadata. Avoid
    # bisecting a loop just because a return lies in its address interval.
    functions = {elf.entry}
    address_entries = set()
    pages = {}
    for (pc, word), (_, op) in zip(words, ops):
        if word & 0xfc000000 == 0x94000000:
            functions.add(op.target)
        if word in (0xd503245f, 0xd50324df):  # BTI c / jc, even in stripped libc
            functions.add(pc)
        if word & 0x1f000000 == 0x10000000:
            imm = ((word >> 5 & 0x7ffff) << 2) | (word >> 29 & 3)
            imm = (imm ^ 0x100000) - 0x100000
            if word >> 31:
                pages[word & 31] = (pc, (pc & ~4095) + (imm << 12))
            elif pc + imm in raw:
                address_entries.add(pc + imm)
        elif word & 0xffc00000 == 0x91000000:
            page = pages.get(word >> 5 & 31)
            if page and pc - page[0] <= 48:
                addr = page[1] + (word >> 10 & 4095)
                if addr in raw:
                    address_entries.add(addr)
    # These are hints only. A spurious pointer adds a legal dispatch entry.
    for seg in elf.segments:
        off = (-seg.address) % 8
        length = max(0, seg.filesz - off) // 8 * 8
        data = memoryview(elf.data)[seg.offset + off:seg.offset + off + length]
        address_entries.update(v for (v,) in struct.iter_unpack("<Q", data) if v in raw)
    groups, start = [], 0
    for i in range(1, len(ops)):
        pc = ops[i][0]
        if pc in (cuts if mode == "block" else functions) or pc != ops[i-1][0] + 4:
            groups.append(ops[start:i])
            start = i
    groups.append(ops[start:])
    chunks = []
    for group in groups:
        while len(group) > 768:
            # A split through a dense loop forces repeated state spills and
            # dispatch. Enlarge the window only when every ordinary cut is busy.
            start_pc = group[0][0]
            limit = min(len(group), 3072)
            changes = [0] * (limit + 2)
            for addr, insn in group:
                if isinstance(insn.target, int) and start_pc <= insn.target <= group[-1][0]:
                    lo, hi = sorted(((addr-start_pc)//4, (insn.target-start_pc)//4))
                    if lo < limit:
                        changes[lo+1] += 1
                        changes[min(hi+1, limit+1)] -= 1
            for i in range(1, limit + 1):
                changes[i] += changes[i - 1]
            def cut_cost(i):
                return changes[i], -i
            split = min(range(384, 769), key=cut_cost)
            if changes[split] > 8:
                split = min(range(384, limit + 1), key=cut_cost)
            if split == len(group):
                break
            chunks.append(group[:split])
            group = group[split:]
        chunks.append(group)
    regions = []
    public = {chunk[0][0] for chunk in chunks} | address_entries | {elf.entry}
    for chunk in chunks:
        lo, hi = chunk[0][0], chunk[-1][0]
        for pc, op in chunk:
            if isinstance(op.target, int) and (op.target < lo or op.target > hi):
                public.add(op.target)
            if raw[pc] == 0xd4000001 or raw[pc] & 0xfc000000 == 0x94000000 or raw[pc] & 0xfffffc1f == 0xd63f0000:
                public.add(pc + 4)
    public = sorted(public)
    labels = sorted(leaders | set(public))
    for chunk in chunks:
        lo, past = chunk[0][0], chunk[-1][0] + 4
        entries = set(public[bisect_left(public, lo):bisect_left(public, past)])
        local_labels = set(labels[bisect_left(labels, lo):bisect_left(labels, past)])
        regions.append(Region(chunk, entries, local_labels, raw))
    return regions


def lookup_code(regions):
    """Each 64-byte bucket points at its first region; holes get no mapping."""
    spans = []
    for i, region in enumerate(regions):
        if not spans or region.start != regions[i-1].end:
            spans.append([])
        spans[-1].append(i)
    lines = []
    tests = []
    for k, ids in enumerate(spans):
        first, end = regions[ids[0]].start, regions[ids[-1]].end
        bucket = []
        i = ids[0]
        for pc in range(first, end, 64):
            while pc >= regions[i].end:
                i += 1
            bucket.append(i)
        typ = "u16" if len(regions) <= 65536 else "u32"
        lines.append(f"static const {typ} bucket_{k}[] = {{")
        for pos in range(0, len(bucket), 32):
            lines.append(", ".join(map(str, bucket[pos:pos+32])) + ",")
        lines.append("};")
        tests.extend([f"if (pc - {number(first)} < {number(end-first)}) {{",
                      f"const Region *r = &regions[bucket_{k}[(pc - {number(first)}) >> 6]];",
                      "while (pc >= r->end) ++r;", "return r;", "}"])
    return [*lines, "const Region *lookup(u64 pc) {", *tests, "bad_target(pc);", "}"]

def vector_loop(region):
    """Large vector loop bodies already use many live physical registers."""
    counts = [0]
    for _, op in region.ops:
        vector = any(re.search(r"\bq\d+", line) for line in op.lines)
        counts.append(counts[-1] + int(vector))
    if counts[-1] >= 8:
        for i, (pc, op) in enumerate(region.ops):
            if isinstance(op.target, int) and region.start <= op.target <= pc - 96:
                first = (op.target - region.start) // 4
                if counts[i] - counts[first] >= 8:
                    return True
    return False


def short_multiply_loop(region):
    """Unrolling small scalar recurrences can put extra adds on the critical path."""
    for end, (pc, back) in enumerate(region.ops):
        if not isinstance(back.target, int) or not region.start <= back.target < pc:
            continue
        if pc - back.target > 64:
            continue
        body = region.ops[(back.target - region.start) // 4:end]
        if any(op.target is not None or op.stop for _, op in body):
            continue
        for addr, _ in body:
            word = region.words[addr]
            # MUL Rd, Rn, Rm with Rd also a source.
            rd = word & 31
            if (word & 0x7fe0fc00 == 0x1b007c00 and rd != 31 and
                    rd in ((word >> 5) & 31, (word >> 16) & 31)):
                return True
    return False


def generate(elf, directory: Path, mode):
    regions = partition(elf, mode)
    tables = JumpTables()
    rules, compact = {}, set()
    for r in regions:
        jumps = linear_loops(r, tables) if mode == "region" else {}
        paths, labels = predicated_paths(r) if mode == "region" else ({}, set())
        rules[r.start] = (jumps, paths, labels)
        if mode == "region" and vector_loop(r):
            compact.add(r.start)
    specialized = {pc for pc, (jumps, paths, _) in rules.items() if jumps or paths}
    inlined = inline_calls(regions, specialized) if mode == "region" else {}
    compact.update(r.start for r in regions if any(pc in inlined and op.target in compact for pc, op in r.ops))
    ranges = {pc: loop for r in regions if r.start in compact for pc, loop in range_loops(r).items()}
    if mode == "region":
        compact.update(r.start for r in regions if short_multiply_loop(r))
    sources, group = [], []
    count = 0
    for r in regions:
        group.append(r)
        count += len(r.ops)
        if count >= 1536 or r is regions[-1]:
            kind = "compact" if any(item.start in compact for item in group) else "code"
            name = f"{kind}_{len(sources)}.c"
            buf = [item.emit(*rules[item.start], inlined, ranges) for item in group]
            (directory / name).write_text('#define RTM_MEMORY_MODE (s->parallel)\n#include "rtm.h"\n' + "\n".join(buf))
            sources.append(name)
            group, count = [], 0
    lines = ['#include "rtm.h"', f'const u64 entry_pc = {number(elf.entry)}, phdr_addr = {number(elf.phdr)};',
             f'const unsigned phdr_count = {elf.phnum};', 'const Segment segments[] = {']
    for s in elf.segments:
        lines.append(f"{{{s.address}ULL, {s.offset}ULL, {s.filesz}ULL, {s.memsz}ULL, {s.flags}}},")
    lines.extend(["};", f"const size_t segment_count = {len(elf.segments)};"])
    lines.extend(f"extern u64 {r.name}(State *, u8 *, u64);" for r in regions)
    lines.append("const Region regions[] = {")
    lines.extend(f"{{{number(r.start)}, {number(r.end)}, {r.name}}}," for r in regions)
    lines.extend(["};", f"const size_t region_count = {len(regions)};"])
    lines.extend(lookup_code(regions))
    (directory / "image.c").write_text("\n".join(lines))
    (directory / "guest.elf").write_bytes(elf.data)
    (directory / "image.S").write_text('.section .rodata\n.globl guest_image\n.balign 16\nguest_image:\n'
                                       '.incbin "guest.elf"\n.section .note.GNU-stack,"",@progbits\n')
    if tables.blob:
        (directory / "jump.bin").write_bytes(tables.blob)
        with (directory / "image.S").open("a") as asm:
            asm.write('.section .rodata\n.globl jump_data\n.balign 16\njump_data:\n.incbin "jump.bin"\n')
    return [*sources, "image.c", "image.S"]
