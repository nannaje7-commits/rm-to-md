.arch armv8.1-a+lse
.text
.global exercise_lse
exercise_lse:
    // x0 points to an aligned scratch block. Return zero on success.
    mov x1,#5
    str x1,[x0]
    mov x2,#7
    casal x1,x2,[x0]
    cmp x1,#5
    b.ne bad
    mov x1,#3
    ldaddal x1,x3,[x0]
    cmp x3,#7
    b.ne bad
    mov w1,#5
    swpab w1,w3,[x0]
    cmp w3,#10
    b.ne bad
    mov w1,#3
    ldsetlh w1,w3,[x0]
    cmp w3,#5
    b.ne bad
    ldclral w1,w3,[x0]
    cmp w3,#7
    b.ne bad
    ldeoral w1,w3,[x0]
    cmp w3,#4
    b.ne bad
    mov w1,#-1
    ldsmin w1,w3,[x0]
    cmp w3,#7
    b.ne bad
    mov w1,#11
    ldsmax w1,w3,[x0]
    cmn w3,#1
    b.ne bad
    mov w1,#4
    ldumin w1,w3,[x0]
    cmp w3,#11
    b.ne bad
    mov w1,#9
    ldumax w1,w3,[x0]
    cmp w3,#4
    b.ne bad
    mov x2,#9
    mov x3,#33
    stp x2,x3,[x0]
    mov x4,#11
    mov x5,#44
    caspal x2,x3,x4,x5,[x0]
    cmp x2,#9
    b.ne bad
    cmp x3,#33
    b.ne bad
    caspal x2,x3,x4,x5,[x0]
    cmp x2,#11
    b.ne bad
    cmp x3,#44
    b.ne bad
    ldaxp x2,x3,[x0]
    add x2,x2,#1
    add x3,x3,#1
    stlxp w4,x2,x3,[x0]
    cbnz w4,bad
    ldp x2,x3,[x0]
    cmp x2,#12
    b.ne bad
    cmp x3,#45
    b.ne bad
    mov w0,#0
    ret
bad:
    mov w0,#1
    ret

.global interference
interference:
    // No register spills, stores or syscalls between the exclusive pair.
    // The writer completes two changes to the reserved line before STXR.
    ldxr x3,[x0]
    ldar w4,[x1]
    add w4,w4,#2
1:  ldar w5,[x1]
    cmp w5,w4
    b.lo 1b
    add x3,x3,#1
    stxr w6,x3,[x0]
    mov w0,w6
    ret

.global add_mixed
add_mixed:
    mov x3,#1
    cbz w2,2f
1:  ldaddal x3,xzr,[x0]
    subs w1,w1,#1
    b.ne 1b
    ret
2:  ldaxr x4,[x0]
    add x4,x4,#1
    stlxr w5,x4,[x0]
    cbnz w5,2b
    subs w1,w1,#1
    b.ne 2b
    ret

.global add_pair
add_pair:
    mov x2,#0
    mov x3,#0
1:  mov x6,x2
    mov x7,x3
    add x4,x2,#1
    add x5,x3,#1
    caspal x2,x3,x4,x5,[x0]
    cmp x6,x2
    ccmp x7,x3,#0,eq
    b.ne 1b
    mov x2,x4
    mov x3,x5
    subs w1,w1,#1
    b.ne 1b
    ret
