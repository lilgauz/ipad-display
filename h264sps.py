"""Mark an H.264 SPS as never reordering frames.

Some hardware encoders (Intel's Quick Sync MFT among them) write an SPS
without VUI bitstream_restriction. A decoder then has to assume frames may
come out of order and holds several back before showing any: on the iPad
that showed video late, and those held frames were drawn later on top of
newer picture tiles (stale windows left on screen, flicker). Adding
max_num_reorder_frames = 0 / max_dec_frame_buffering = refs makes it show
every frame as soon as it is decoded. An SPS that already says so, or that
can't be parsed, is returned unchanged.
"""

_HIGH = {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}


def _unescape(b):
    out, zeros = bytearray(), 0
    for x in b:
        if zeros >= 2 and x == 3:
            zeros = 0
            continue
        out.append(x)
        zeros = zeros + 1 if x == 0 else 0
    return bytes(out)


def _escape(b):
    out, zeros = bytearray(), 0
    for x in b:
        if zeros >= 2 and x <= 3:
            out.append(3)
            zeros = 0
        out.append(x)
        zeros = zeros + 1 if x == 0 else 0
    return bytes(out)


class _R:
    def __init__(self, data):
        self.d, self.p = data, 0

    def u(self, n):
        v = 0
        for _ in range(n):
            byte = self.d[self.p >> 3]          # IndexError past the end: caller gives up
            v = (v << 1) | ((byte >> (7 - (self.p & 7))) & 1)
            self.p += 1
        return v

    def ue(self):
        z = 0
        while self.u(1) == 0:
            z += 1
            if z > 31:
                raise ValueError("bad exp-golomb")
        return (1 << z) - 1 + self.u(z)

    def se(self):
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


class _W:
    def __init__(self):
        self.bits = []

    def u(self, n, v):
        self.bits += [(v >> (n - 1 - i)) & 1 for i in range(n)]

    def ue(self, v):
        v += 1
        n = v.bit_length()
        self.u(n - 1, 0)
        self.u(n, v)

    def data(self):
        self.bits.append(1)                     # rbsp_stop_one_bit
        while len(self.bits) % 8:
            self.bits.append(0)
        return bytes(int("".join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits), 8))


def _hrd(r):
    cnt = r.ue()
    r.u(4); r.u(4)
    for _ in range(cnt + 1):
        r.ue(); r.ue(); r.u(1)
    r.u(5); r.u(5); r.u(5); r.u(5)


def _scan(rb):
    """(max_num_ref_frames, bit position of vui_parameters_present_flag,
    bit position of bitstream_restriction_flag or None without VUI,
    whether that flag is set)."""
    r = _R(rb)
    profile = r.u(8); r.u(8); r.u(8)
    r.ue()
    if profile in _HIGH:
        chroma = r.ue()
        if chroma == 3:
            r.u(1)
        r.ue(); r.ue(); r.u(1)
        if r.u(1):
            for i in range(12 if chroma == 3 else 8):
                if r.u(1):
                    last = nxt = 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + r.se() + 256) % 256
                        last = nxt or last
    r.ue()
    poc = r.ue()
    if poc == 0:
        r.ue()
    elif poc == 1:
        r.u(1); r.se(); r.se()
        for _ in range(r.ue()):
            r.se()
    refs = r.ue()
    r.u(1); r.ue(); r.ue()
    if not r.u(1):
        r.u(1)
    r.u(1)
    if r.u(1):
        r.ue(); r.ue(); r.ue(); r.ue()
    vui_at = r.p
    if not r.u(1):
        return refs, vui_at, None, False
    if r.u(1):
        if r.u(8) == 255:
            r.u(16); r.u(16)
    if r.u(1):
        r.u(1)
    if r.u(1):
        r.u(3); r.u(1)
        if r.u(1):
            r.u(8); r.u(8); r.u(8)
    if r.u(1):
        r.ue(); r.ue()
    if r.u(1):
        r.u(32); r.u(32); r.u(1)
    nal = r.u(1)
    if nal:
        _hrd(r)
    vcl = r.u(1)
    if vcl:
        _hrd(r)
    if nal or vcl:
        r.u(1)
    r.u(1)
    cut = r.p
    return refs, vui_at, cut, bool(r.u(1))


def _bits(rb, n):
    return [(rb[i >> 3] >> (7 - (i & 7))) & 1 for i in range(n)]


def low_delay(sps):
    """sps: one SPS NAL (header byte included, no start code)."""
    try:
        rb = _unescape(sps[1:])
        refs, vui_at, cut, restricted = _scan(rb)
        if restricted:
            return sps                          # already says how frames come out
        w = _W()
        if cut is None:                         # no VUI before: add an empty one
            w.bits = _bits(rb, vui_at)
            w.u(1, 1)                           # vui_parameters_present_flag
            w.u(8, 0)                           # aspect, overscan, signal, chroma loc, timing, nal hrd, vcl hrd, pic_struct
        else:
            w.bits = _bits(rb, cut)
        w.u(1, 1)                               # bitstream_restriction_flag
        w.u(1, 1)                               # motion_vectors_over_pic_boundaries
        w.ue(2); w.ue(1); w.ue(16); w.ue(16)
        w.ue(0)                                 # max_num_reorder_frames
        w.ue(max(1, refs))                      # max_dec_frame_buffering
        return sps[:1] + _escape(w.data())
    except (IndexError, ValueError):
        return sps
