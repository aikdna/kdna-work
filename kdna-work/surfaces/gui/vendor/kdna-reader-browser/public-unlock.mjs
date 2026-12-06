/*! noble-hashes - MIT License (c) 2022 Paul Miller (paulmillr.com) */
function ze(t) {
  return t instanceof Uint8Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint8Array";
}
function v(t) {
  if (!Number.isSafeInteger(t) || t < 0)
    throw new Error("positive integer expected, got " + t);
}
function st(t, ...e) {
  if (!ze(t))
    throw new Error("Uint8Array expected");
  if (e.length > 0 && !e.includes(t.length))
    throw new Error("Uint8Array expected of length " + e + ", got length=" + t.length);
}
function pe(t) {
  if (typeof t != "function" || typeof t.create != "function")
    throw new Error("Hash should be wrapped by utils.createHasher");
  v(t.outputLen), v(t.blockLen);
}
function gt(t, e = !0) {
  if (t.destroyed)
    throw new Error("Hash instance has been destroyed");
  if (e && t.finished)
    throw new Error("Hash#digest() has already been called");
}
function ye(t, e) {
  st(t);
  const n = e.outputLen;
  if (t.length < n)
    throw new Error("digestInto() expects output buffer of length at least " + n);
}
function _t(t) {
  return new Uint8Array(t.buffer, t.byteOffset, t.byteLength);
}
function rt(t) {
  return new Uint32Array(t.buffer, t.byteOffset, Math.floor(t.byteLength / 4));
}
function C(...t) {
  for (let e = 0; e < t.length; e++)
    t[e].fill(0);
}
function Bt(t) {
  return new DataView(t.buffer, t.byteOffset, t.byteLength);
}
function M(t, e) {
  return t << 32 - e | t >>> e;
}
function A(t, e) {
  return t << e | t >>> 32 - e >>> 0;
}
const ge = new Uint8Array(new Uint32Array([287454020]).buffer)[0] === 68;
function we(t) {
  return t << 24 & 4278190080 | t << 8 & 16711680 | t >>> 8 & 65280 | t >>> 24 & 255;
}
const G = ge ? (t) => t : (t) => we(t);
function Ze(t) {
  for (let e = 0; e < t.length; e++)
    t[e] = we(t[e]);
  return t;
}
const tt = ge ? (t) => t : Ze, be = async () => {
};
async function ne(t, e, n) {
  let r = Date.now();
  for (let s = 0; s < t; s++) {
    n(s);
    const o = Date.now() - r;
    o >= 0 && o < e || (await be(), r += o);
  }
}
function Ee(t) {
  if (typeof t != "string")
    throw new Error("string expected");
  return new Uint8Array(new TextEncoder().encode(t));
}
function ot(t) {
  return typeof t == "string" && (t = Ee(t)), st(t), t;
}
function xt(t) {
  return typeof t == "string" && (t = Ee(t)), st(t), t;
}
function Ae(t, e) {
  if (e !== void 0 && {}.toString.call(e) !== "[object Object]")
    throw new Error("options should be object or undefined");
  return Object.assign(t, e);
}
class Wt {
}
function Xe(t) {
  const e = (r) => t().update(ot(r)).digest(), n = t();
  return e.outputLen = n.outputLen, e.blockLen = n.blockLen, e.create = () => t(), e;
}
function Ye(t) {
  const e = (r, s) => t(s).update(ot(r)).digest(), n = t({});
  return e.outputLen = n.outputLen, e.blockLen = n.blockLen, e.create = (r) => t(r), e;
}
class _e extends Wt {
  constructor(e, n) {
    super(), this.finished = !1, this.destroyed = !1, pe(e);
    const r = ot(n);
    if (this.iHash = e.create(), typeof this.iHash.update != "function")
      throw new Error("Expected instance of class which extends utils.Hash");
    this.blockLen = this.iHash.blockLen, this.outputLen = this.iHash.outputLen;
    const s = this.blockLen, o = new Uint8Array(s);
    o.set(r.length > s ? e.create().update(r).digest() : r);
    for (let c = 0; c < o.length; c++)
      o[c] ^= 54;
    this.iHash.update(o), this.oHash = e.create();
    for (let c = 0; c < o.length; c++)
      o[c] ^= 106;
    this.oHash.update(o), C(o);
  }
  update(e) {
    return gt(this), this.iHash.update(e), this;
  }
  digestInto(e) {
    gt(this), st(e, this.outputLen), this.finished = !0, this.iHash.digestInto(e), this.oHash.update(e), this.oHash.digestInto(e), this.destroy();
  }
  digest() {
    const e = new Uint8Array(this.oHash.outputLen);
    return this.digestInto(e), e;
  }
  _cloneInto(e) {
    e || (e = Object.create(Object.getPrototypeOf(this), {}));
    const { oHash: n, iHash: r, finished: s, destroyed: o, blockLen: c, outputLen: i } = this;
    return e = e, e.finished = s, e.destroyed = o, e.blockLen = c, e.outputLen = i, e.oHash = n._cloneInto(e.oHash), e.iHash = r._cloneInto(e.iHash), e;
  }
  clone() {
    return this._cloneInto();
  }
  destroy() {
    this.destroyed = !0, this.oHash.destroy(), this.iHash.destroy();
  }
}
const xe = (t, e, n) => new _e(t, e).update(n).digest();
xe.create = (t, e) => new _e(t, e);
function qe(t, e, n, r) {
  pe(t);
  const s = Ae({ dkLen: 32, asyncTick: 10 }, r), { c: o, dkLen: c, asyncTick: i } = s;
  if (v(o), v(c), v(i), o < 1)
    throw new Error("iterations (c) should be >= 1");
  const f = xt(e), l = xt(n), a = new Uint8Array(c), h = xe.create(t, f), p = h._cloneInto().update(l);
  return { c: o, dkLen: c, asyncTick: i, DK: a, PRF: h, PRFSalt: p };
}
function Je(t, e, n, r, s) {
  return t.destroy(), e.destroy(), r && r.destroy(), C(s), n;
}
function me(t, e, n, r) {
  const { c: s, dkLen: o, DK: c, PRF: i, PRFSalt: f } = qe(t, e, n, r);
  let l;
  const a = new Uint8Array(4), h = Bt(a), p = new Uint8Array(i.outputLen);
  for (let y = 1, d = 0; d < o; y++, d += i.outputLen) {
    const u = c.subarray(d, d + i.outputLen);
    h.setInt32(0, y, !1), (l = f._cloneInto(l)).update(a).digestInto(p), u.set(p.subarray(0, u.length));
    for (let w = 1; w < s; w++) {
      i._cloneInto(l).update(p).digestInto(p);
      for (let b = 0; b < u.length; b++)
        u[b] ^= p[b];
    }
  }
  return Je(i, f, c, l, p);
}
function Qe(t, e, n, r) {
  if (typeof t.setBigUint64 == "function")
    return t.setBigUint64(e, n, r);
  const s = BigInt(32), o = BigInt(4294967295), c = Number(n >> s & o), i = Number(n & o), f = r ? 4 : 0, l = r ? 0 : 4;
  t.setUint32(e + f, c, r), t.setUint32(e + l, i, r);
}
function tn(t, e, n) {
  return t & e ^ ~t & n;
}
function en(t, e, n) {
  return t & e ^ t & n ^ e & n;
}
class nn extends Wt {
  constructor(e, n, r, s) {
    super(), this.finished = !1, this.length = 0, this.pos = 0, this.destroyed = !1, this.blockLen = e, this.outputLen = n, this.padOffset = r, this.isLE = s, this.buffer = new Uint8Array(e), this.view = Bt(this.buffer);
  }
  update(e) {
    gt(this), e = ot(e), st(e);
    const { view: n, buffer: r, blockLen: s } = this, o = e.length;
    for (let c = 0; c < o; ) {
      const i = Math.min(s - this.pos, o - c);
      if (i === s) {
        const f = Bt(e);
        for (; s <= o - c; c += s)
          this.process(f, c);
        continue;
      }
      r.set(e.subarray(c, c + i), this.pos), this.pos += i, c += i, this.pos === s && (this.process(n, 0), this.pos = 0);
    }
    return this.length += e.length, this.roundClean(), this;
  }
  digestInto(e) {
    gt(this), ye(e, this), this.finished = !0;
    const { buffer: n, view: r, blockLen: s, isLE: o } = this;
    let { pos: c } = this;
    n[c++] = 128, C(this.buffer.subarray(c)), this.padOffset > s - c && (this.process(r, 0), c = 0);
    for (let h = c; h < s; h++)
      n[h] = 0;
    Qe(r, s - 8, BigInt(this.length * 8), o), this.process(r, 0);
    const i = Bt(e), f = this.outputLen;
    if (f % 4)
      throw new Error("_sha2: outputLen should be aligned to 32bit");
    const l = f / 4, a = this.get();
    if (l > a.length)
      throw new Error("_sha2: outputLen bigger than state");
    for (let h = 0; h < l; h++)
      i.setUint32(4 * h, a[h], o);
  }
  digest() {
    const { buffer: e, outputLen: n } = this;
    this.digestInto(e);
    const r = e.slice(0, n);
    return this.destroy(), r;
  }
  _cloneInto(e) {
    e || (e = new this.constructor()), e.set(...this.get());
    const { blockLen: n, buffer: r, length: s, finished: o, destroyed: c, pos: i } = this;
    return e.destroyed = c, e.finished = o, e.length = s, e.pos = i, s % n && e.buffer.set(r), e;
  }
  clone() {
    return this._cloneInto();
  }
}
const z = /* @__PURE__ */ Uint32Array.from([
  1779033703,
  3144134277,
  1013904242,
  2773480762,
  1359893119,
  2600822924,
  528734635,
  1541459225
]), Lt = /* @__PURE__ */ BigInt(2 ** 32 - 1), re = /* @__PURE__ */ BigInt(32);
function rn(t, e = !1) {
  return e ? { h: Number(t & Lt), l: Number(t >> re & Lt) } : { h: Number(t >> re & Lt) | 0, l: Number(t & Lt) | 0 };
}
const It = (t, e, n) => t >>> n | e << 32 - n, Dt = (t, e, n) => t << 32 - n | e >>> n, Le = (t, e, n) => t << 64 - n | e >>> n - 32, Ue = (t, e, n) => t >>> n - 32 | e << 64 - n, ke = (t, e) => e, Ne = (t, e) => t;
function Be(t, e, n, r) {
  const s = (e >>> 0) + (r >>> 0);
  return { h: t + n + (s / 2 ** 32 | 0) | 0, l: s | 0 };
}
const zt = (t, e, n) => (t >>> 0) + (e >>> 0) + (n >>> 0), Zt = (t, e, n, r) => e + n + r + (t / 2 ** 32 | 0) | 0, on = /* @__PURE__ */ Uint32Array.from([
  1116352408,
  1899447441,
  3049323471,
  3921009573,
  961987163,
  1508970993,
  2453635748,
  2870763221,
  3624381080,
  310598401,
  607225278,
  1426881987,
  1925078388,
  2162078206,
  2614888103,
  3248222580,
  3835390401,
  4022224774,
  264347078,
  604807628,
  770255983,
  1249150122,
  1555081692,
  1996064986,
  2554220882,
  2821834349,
  2952996808,
  3210313671,
  3336571891,
  3584528711,
  113926993,
  338241895,
  666307205,
  773529912,
  1294757372,
  1396182291,
  1695183700,
  1986661051,
  2177026350,
  2456956037,
  2730485921,
  2820302411,
  3259730800,
  3345764771,
  3516065817,
  3600352804,
  4094571909,
  275423344,
  430227734,
  506948616,
  659060556,
  883997877,
  958139571,
  1322822218,
  1537002063,
  1747873779,
  1955562222,
  2024104815,
  2227730452,
  2361852424,
  2428436474,
  2756734187,
  3204031479,
  3329325298
]), Z = /* @__PURE__ */ new Uint32Array(64);
class sn extends nn {
  constructor(e = 32) {
    super(64, e, 8, !1), this.A = z[0] | 0, this.B = z[1] | 0, this.C = z[2] | 0, this.D = z[3] | 0, this.E = z[4] | 0, this.F = z[5] | 0, this.G = z[6] | 0, this.H = z[7] | 0;
  }
  get() {
    const { A: e, B: n, C: r, D: s, E: o, F: c, G: i, H: f } = this;
    return [e, n, r, s, o, c, i, f];
  }
  // prettier-ignore
  set(e, n, r, s, o, c, i, f) {
    this.A = e | 0, this.B = n | 0, this.C = r | 0, this.D = s | 0, this.E = o | 0, this.F = c | 0, this.G = i | 0, this.H = f | 0;
  }
  process(e, n) {
    for (let h = 0; h < 16; h++, n += 4)
      Z[h] = e.getUint32(n, !1);
    for (let h = 16; h < 64; h++) {
      const p = Z[h - 15], y = Z[h - 2], d = M(p, 7) ^ M(p, 18) ^ p >>> 3, u = M(y, 17) ^ M(y, 19) ^ y >>> 10;
      Z[h] = u + Z[h - 7] + d + Z[h - 16] | 0;
    }
    let { A: r, B: s, C: o, D: c, E: i, F: f, G: l, H: a } = this;
    for (let h = 0; h < 64; h++) {
      const p = M(i, 6) ^ M(i, 11) ^ M(i, 25), y = a + p + tn(i, f, l) + on[h] + Z[h] | 0, u = (M(r, 2) ^ M(r, 13) ^ M(r, 22)) + en(r, s, o) | 0;
      a = l, l = f, f = i, i = c + y | 0, c = o, o = s, s = r, r = y + u | 0;
    }
    r = r + this.A | 0, s = s + this.B | 0, o = o + this.C | 0, c = c + this.D | 0, i = i + this.E | 0, f = f + this.F | 0, l = l + this.G | 0, a = a + this.H | 0, this.set(r, s, o, c, i, f, l, a);
  }
  roundClean() {
    C(Z);
  }
  destroy() {
    this.set(0, 0, 0, 0, 0, 0, 0, 0), C(this.buffer);
  }
}
const Ie = /* @__PURE__ */ Xe(() => new sn());
function oe(t, e, n, r, s, o) {
  let c = t[e++] ^ n[r++], i = t[e++] ^ n[r++], f = t[e++] ^ n[r++], l = t[e++] ^ n[r++], a = t[e++] ^ n[r++], h = t[e++] ^ n[r++], p = t[e++] ^ n[r++], y = t[e++] ^ n[r++], d = t[e++] ^ n[r++], u = t[e++] ^ n[r++], w = t[e++] ^ n[r++], b = t[e++] ^ n[r++], E = t[e++] ^ n[r++], L = t[e++] ^ n[r++], _ = t[e++] ^ n[r++], k = t[e++] ^ n[r++], U = c, B = i, S = f, P = l, m = a, T = h, H = p, it = y, ct = d, ft = u, lt = w, ht = b, at = E, ut = L, dt = _, pt = k;
  for (let ee = 0; ee < 8; ee += 2)
    m ^= A(U + at | 0, 7), ct ^= A(m + U | 0, 9), at ^= A(ct + m | 0, 13), U ^= A(at + ct | 0, 18), ft ^= A(T + B | 0, 7), ut ^= A(ft + T | 0, 9), B ^= A(ut + ft | 0, 13), T ^= A(B + ut | 0, 18), dt ^= A(lt + H | 0, 7), S ^= A(dt + lt | 0, 9), H ^= A(S + dt | 0, 13), lt ^= A(H + S | 0, 18), P ^= A(pt + ht | 0, 7), it ^= A(P + pt | 0, 9), ht ^= A(it + P | 0, 13), pt ^= A(ht + it | 0, 18), B ^= A(U + P | 0, 7), S ^= A(B + U | 0, 9), P ^= A(S + B | 0, 13), U ^= A(P + S | 0, 18), H ^= A(T + m | 0, 7), it ^= A(H + T | 0, 9), m ^= A(it + H | 0, 13), T ^= A(m + it | 0, 18), ht ^= A(lt + ft | 0, 7), ct ^= A(ht + lt | 0, 9), ft ^= A(ct + ht | 0, 13), lt ^= A(ft + ct | 0, 18), at ^= A(pt + dt | 0, 7), ut ^= A(at + pt | 0, 9), dt ^= A(ut + at | 0, 13), pt ^= A(dt + ut | 0, 18);
  s[o++] = c + U | 0, s[o++] = i + B | 0, s[o++] = f + S | 0, s[o++] = l + P | 0, s[o++] = a + m | 0, s[o++] = h + T | 0, s[o++] = p + H | 0, s[o++] = y + it | 0, s[o++] = d + ct | 0, s[o++] = u + ft | 0, s[o++] = w + lt | 0, s[o++] = b + ht | 0, s[o++] = E + at | 0, s[o++] = L + ut | 0, s[o++] = _ + dt | 0, s[o++] = k + pt | 0;
}
function Ht(t, e, n, r, s) {
  let o = r + 0, c = r + 16 * s;
  for (let i = 0; i < 16; i++)
    n[c + i] = t[e + (2 * s - 1) * 16 + i];
  for (let i = 0; i < s; i++, o += 16, e += 16)
    oe(n, c, t, e, n, o), i > 0 && (c += 16), oe(n, o, t, e += 16, n, c);
}
function cn(t, e, n) {
  const r = Ae({
    dkLen: 32,
    asyncTick: 10,
    maxmem: 1073742848
  }, n), { N: s, r: o, p: c, dkLen: i, asyncTick: f, maxmem: l, onProgress: a } = r;
  if (v(s), v(o), v(c), v(i), v(f), v(l), a !== void 0 && typeof a != "function")
    throw new Error("progressCb should be function");
  const h = 128 * o, p = h / 4, y = Math.pow(2, 32);
  if (s <= 1 || (s & s - 1) !== 0 || s > y)
    throw new Error("Scrypt: N must be larger than 1, a power of 2, and less than 2^32");
  if (c < 0 || c > (y - 1) * 32 / h)
    throw new Error("Scrypt: p must be a positive integer less than or equal to ((2^32 - 1) * 32) / (128 * r)");
  if (i < 0 || i > (y - 1) * 32)
    throw new Error("Scrypt: dkLen should be positive integer less than or equal to (2^32 - 1) * 32");
  if (h * (s + c) > l)
    throw new Error("Scrypt: memused is bigger than maxMem. Expected 128 * r * (N + p) > maxmem of " + l);
  const u = me(Ie, t, e, { c: 1, dkLen: h * c }), w = rt(u), b = rt(new Uint8Array(h * s)), E = rt(new Uint8Array(h));
  let L = () => {
  };
  if (a) {
    const _ = 2 * s * c, k = Math.max(Math.floor(_ / 1e4), 1);
    let U = 0;
    L = () => {
      U++, a && (!(U % k) || U === _) && a(U / _);
    };
  }
  return { N: s, r: o, p: c, dkLen: i, blockSize32: p, V: b, B32: w, B: u, tmp: E, blockMixCb: L, asyncTick: f };
}
function fn(t, e, n, r, s) {
  const o = me(Ie, t, n, { c: 1, dkLen: e });
  return C(n, r, s), o;
}
async function ln(t, e, n) {
  const { N: r, r: s, p: o, dkLen: c, blockSize32: i, V: f, B32: l, B: a, tmp: h, blockMixCb: p, asyncTick: y } = cn(t, e, n);
  tt(l);
  for (let d = 0; d < o; d++) {
    const u = i * d;
    for (let b = 0; b < i; b++)
      f[b] = l[u + b];
    let w = 0;
    await ne(r - 1, y, () => {
      Ht(f, w, f, w += i, s), p();
    }), Ht(f, (r - 1) * i, l, u, s), p(), await ne(r, y, () => {
      const b = l[u + i - 16] % r;
      for (let E = 0; E < i; E++)
        h[E] = l[u + E] ^ f[b * i + E];
      Ht(h, 0, l, u, s), p();
    });
  }
  return tt(l), fn(t, c, a, f, h);
}
const hn = /* @__PURE__ */ Uint8Array.from([
  0,
  1,
  2,
  3,
  4,
  5,
  6,
  7,
  8,
  9,
  10,
  11,
  12,
  13,
  14,
  15,
  14,
  10,
  4,
  8,
  9,
  15,
  13,
  6,
  1,
  12,
  0,
  2,
  11,
  7,
  5,
  3,
  11,
  8,
  12,
  0,
  5,
  2,
  15,
  13,
  10,
  14,
  3,
  6,
  7,
  1,
  9,
  4,
  7,
  9,
  3,
  1,
  13,
  12,
  11,
  14,
  2,
  6,
  5,
  10,
  4,
  0,
  15,
  8,
  9,
  0,
  5,
  7,
  2,
  4,
  10,
  15,
  14,
  1,
  11,
  12,
  6,
  8,
  3,
  13,
  2,
  12,
  6,
  10,
  0,
  11,
  8,
  3,
  4,
  13,
  7,
  5,
  15,
  14,
  1,
  9,
  12,
  5,
  1,
  15,
  14,
  13,
  4,
  10,
  0,
  7,
  6,
  3,
  9,
  2,
  8,
  11,
  13,
  11,
  7,
  14,
  12,
  1,
  3,
  9,
  5,
  0,
  15,
  4,
  8,
  6,
  2,
  10,
  6,
  15,
  14,
  9,
  11,
  3,
  0,
  8,
  12,
  2,
  13,
  7,
  1,
  4,
  10,
  5,
  10,
  2,
  8,
  4,
  7,
  6,
  1,
  5,
  15,
  11,
  9,
  14,
  3,
  12,
  13,
  0,
  0,
  1,
  2,
  3,
  4,
  5,
  6,
  7,
  8,
  9,
  10,
  11,
  12,
  13,
  14,
  15,
  14,
  10,
  4,
  8,
  9,
  15,
  13,
  6,
  1,
  12,
  0,
  2,
  11,
  7,
  5,
  3,
  // Blake1, unused in others
  11,
  8,
  12,
  0,
  5,
  2,
  15,
  13,
  10,
  14,
  3,
  6,
  7,
  1,
  9,
  4,
  7,
  9,
  3,
  1,
  13,
  12,
  11,
  14,
  2,
  6,
  5,
  10,
  4,
  0,
  15,
  8,
  9,
  0,
  5,
  7,
  2,
  4,
  10,
  15,
  14,
  1,
  11,
  12,
  6,
  8,
  3,
  13,
  2,
  12,
  6,
  10,
  0,
  11,
  8,
  3,
  4,
  13,
  7,
  5,
  15,
  14,
  1,
  9
]), I = /* @__PURE__ */ Uint32Array.from([
  4089235720,
  1779033703,
  2227873595,
  3144134277,
  4271175723,
  1013904242,
  1595750129,
  2773480762,
  2917565137,
  1359893119,
  725511199,
  2600822924,
  4215389547,
  528734635,
  327033209,
  1541459225
]), g = /* @__PURE__ */ new Uint32Array(32);
function X(t, e, n, r, s, o) {
  const c = s[o], i = s[o + 1];
  let f = g[2 * t], l = g[2 * t + 1], a = g[2 * e], h = g[2 * e + 1], p = g[2 * n], y = g[2 * n + 1], d = g[2 * r], u = g[2 * r + 1], w = zt(f, a, c);
  l = Zt(w, l, h, i), f = w | 0, { Dh: u, Dl: d } = { Dh: u ^ l, Dl: d ^ f }, { Dh: u, Dl: d } = { Dh: ke(u, d), Dl: Ne(u) }, { h: y, l: p } = Be(y, p, u, d), { Bh: h, Bl: a } = { Bh: h ^ y, Bl: a ^ p }, { Bh: h, Bl: a } = { Bh: It(h, a, 24), Bl: Dt(h, a, 24) }, g[2 * t] = f, g[2 * t + 1] = l, g[2 * e] = a, g[2 * e + 1] = h, g[2 * n] = p, g[2 * n + 1] = y, g[2 * r] = d, g[2 * r + 1] = u;
}
function Y(t, e, n, r, s, o) {
  const c = s[o], i = s[o + 1];
  let f = g[2 * t], l = g[2 * t + 1], a = g[2 * e], h = g[2 * e + 1], p = g[2 * n], y = g[2 * n + 1], d = g[2 * r], u = g[2 * r + 1], w = zt(f, a, c);
  l = Zt(w, l, h, i), f = w | 0, { Dh: u, Dl: d } = { Dh: u ^ l, Dl: d ^ f }, { Dh: u, Dl: d } = { Dh: It(u, d, 16), Dl: Dt(u, d, 16) }, { h: y, l: p } = Be(y, p, u, d), { Bh: h, Bl: a } = { Bh: h ^ y, Bl: a ^ p }, { Bh: h, Bl: a } = { Bh: Le(h, a, 63), Bl: Ue(h, a, 63) }, g[2 * t] = f, g[2 * t + 1] = l, g[2 * e] = a, g[2 * e + 1] = h, g[2 * n] = p, g[2 * n + 1] = y, g[2 * r] = d, g[2 * r + 1] = u;
}
function an(t, e = {}, n, r, s) {
  if (v(n), t < 0 || t > n)
    throw new Error("outputLen bigger than keyLen");
  const { key: o, salt: c, personalization: i } = e;
  if (o !== void 0 && (o.length < 1 || o.length > n))
    throw new Error("key length must be undefined or 1.." + n);
  if (c !== void 0 && c.length !== r)
    throw new Error("salt must be undefined or " + r);
  if (i !== void 0 && i.length !== s)
    throw new Error("personalization must be undefined or " + s);
}
class un extends Wt {
  constructor(e, n) {
    super(), this.finished = !1, this.destroyed = !1, this.length = 0, this.pos = 0, v(e), v(n), this.blockLen = e, this.outputLen = n, this.buffer = new Uint8Array(e), this.buffer32 = rt(this.buffer);
  }
  update(e) {
    gt(this), e = ot(e), st(e);
    const { blockLen: n, buffer: r, buffer32: s } = this, o = e.length, c = e.byteOffset, i = e.buffer;
    for (let f = 0; f < o; ) {
      this.pos === n && (tt(s), this.compress(s, 0, !1), tt(s), this.pos = 0);
      const l = Math.min(n - this.pos, o - f), a = c + f;
      if (l === n && !(a % 4) && f + l < o) {
        const h = new Uint32Array(i, a, Math.floor((o - f) / 4));
        tt(h);
        for (let p = 0; f + n < o; p += s.length, f += n)
          this.length += n, this.compress(h, p, !1);
        tt(h);
        continue;
      }
      r.set(e.subarray(f, f + l), this.pos), this.pos += l, this.length += l, f += l;
    }
    return this;
  }
  digestInto(e) {
    gt(this), ye(e, this);
    const { pos: n, buffer32: r } = this;
    this.finished = !0, C(this.buffer.subarray(n)), tt(r), this.compress(r, 0, !0), tt(r);
    const s = rt(e);
    this.get().forEach((o, c) => s[c] = G(o));
  }
  digest() {
    const { buffer: e, outputLen: n } = this;
    this.digestInto(e);
    const r = e.slice(0, n);
    return this.destroy(), r;
  }
  _cloneInto(e) {
    const { buffer: n, length: r, finished: s, destroyed: o, outputLen: c, pos: i } = this;
    return e || (e = new this.constructor({ dkLen: c })), e.set(...this.get()), e.buffer.set(n), e.destroyed = o, e.finished = s, e.length = r, e.pos = i, e.outputLen = c, e;
  }
  clone() {
    return this._cloneInto();
  }
}
class dn extends un {
  constructor(e = {}) {
    const n = e.dkLen === void 0 ? 64 : e.dkLen;
    super(128, n), this.v0l = I[0] | 0, this.v0h = I[1] | 0, this.v1l = I[2] | 0, this.v1h = I[3] | 0, this.v2l = I[4] | 0, this.v2h = I[5] | 0, this.v3l = I[6] | 0, this.v3h = I[7] | 0, this.v4l = I[8] | 0, this.v4h = I[9] | 0, this.v5l = I[10] | 0, this.v5h = I[11] | 0, this.v6l = I[12] | 0, this.v6h = I[13] | 0, this.v7l = I[14] | 0, this.v7h = I[15] | 0, an(n, e, 64, 16, 16);
    let { key: r, personalization: s, salt: o } = e, c = 0;
    if (r !== void 0 && (r = ot(r), c = r.length), this.v0l ^= this.outputLen | c << 8 | 65536 | 1 << 24, o !== void 0) {
      o = ot(o);
      const i = rt(o);
      this.v4l ^= G(i[0]), this.v4h ^= G(i[1]), this.v5l ^= G(i[2]), this.v5h ^= G(i[3]);
    }
    if (s !== void 0) {
      s = ot(s);
      const i = rt(s);
      this.v6l ^= G(i[0]), this.v6h ^= G(i[1]), this.v7l ^= G(i[2]), this.v7h ^= G(i[3]);
    }
    if (r !== void 0) {
      const i = new Uint8Array(this.blockLen);
      i.set(r), this.update(i);
    }
  }
  // prettier-ignore
  get() {
    let { v0l: e, v0h: n, v1l: r, v1h: s, v2l: o, v2h: c, v3l: i, v3h: f, v4l: l, v4h: a, v5l: h, v5h: p, v6l: y, v6h: d, v7l: u, v7h: w } = this;
    return [e, n, r, s, o, c, i, f, l, a, h, p, y, d, u, w];
  }
  // prettier-ignore
  set(e, n, r, s, o, c, i, f, l, a, h, p, y, d, u, w) {
    this.v0l = e | 0, this.v0h = n | 0, this.v1l = r | 0, this.v1h = s | 0, this.v2l = o | 0, this.v2h = c | 0, this.v3l = i | 0, this.v3h = f | 0, this.v4l = l | 0, this.v4h = a | 0, this.v5l = h | 0, this.v5h = p | 0, this.v6l = y | 0, this.v6h = d | 0, this.v7l = u | 0, this.v7h = w | 0;
  }
  compress(e, n, r) {
    this.get().forEach((f, l) => g[l] = f), g.set(I, 16);
    let { h: s, l: o } = rn(BigInt(this.length));
    g[24] = I[8] ^ o, g[25] = I[9] ^ s, r && (g[28] = ~g[28], g[29] = ~g[29]);
    let c = 0;
    const i = hn;
    for (let f = 0; f < 12; f++)
      X(0, 4, 8, 12, e, n + 2 * i[c++]), Y(0, 4, 8, 12, e, n + 2 * i[c++]), X(1, 5, 9, 13, e, n + 2 * i[c++]), Y(1, 5, 9, 13, e, n + 2 * i[c++]), X(2, 6, 10, 14, e, n + 2 * i[c++]), Y(2, 6, 10, 14, e, n + 2 * i[c++]), X(3, 7, 11, 15, e, n + 2 * i[c++]), Y(3, 7, 11, 15, e, n + 2 * i[c++]), X(0, 5, 10, 15, e, n + 2 * i[c++]), Y(0, 5, 10, 15, e, n + 2 * i[c++]), X(1, 6, 11, 12, e, n + 2 * i[c++]), Y(1, 6, 11, 12, e, n + 2 * i[c++]), X(2, 7, 8, 13, e, n + 2 * i[c++]), Y(2, 7, 8, 13, e, n + 2 * i[c++]), X(3, 4, 9, 14, e, n + 2 * i[c++]), Y(3, 4, 9, 14, e, n + 2 * i[c++]);
    this.v0l ^= g[0] ^ g[16], this.v0h ^= g[1] ^ g[17], this.v1l ^= g[2] ^ g[18], this.v1h ^= g[3] ^ g[19], this.v2l ^= g[4] ^ g[20], this.v2h ^= g[5] ^ g[21], this.v3l ^= g[6] ^ g[22], this.v3h ^= g[7] ^ g[23], this.v4l ^= g[8] ^ g[24], this.v4h ^= g[9] ^ g[25], this.v5l ^= g[10] ^ g[26], this.v5h ^= g[11] ^ g[27], this.v6l ^= g[12] ^ g[28], this.v6h ^= g[13] ^ g[29], this.v7l ^= g[14] ^ g[30], this.v7h ^= g[15] ^ g[31], C(g);
  }
  destroy() {
    this.destroyed = !0, C(this.buffer32), this.set(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
  }
}
const bt = /* @__PURE__ */ Ye((t) => new dn(t)), De = { Argond2d: 0, Argon2i: 1, Argon2id: 2 }, Et = 4, se = (t) => t === void 0 ? Uint8Array.of() : xt(t);
function Mt(t, e) {
  const n = t & 65535, r = t >>> 16, s = e & 65535, o = e >>> 16, c = Math.imul(n, s), i = Math.imul(r, s), f = Math.imul(n, o), l = Math.imul(r, o), a = (c >>> 16) + (i & 65535) + f, h = l + (i >>> 16) + (a >>> 16) | 0, p = a << 16 | c & 65535;
  return { h, l: p };
}
function pn(t, e) {
  const { h: n, l: r } = Mt(t, e);
  return { h: (n << 1 | r >>> 31) & 4294967295, l: r << 1 & 4294967295 };
}
function Ut(t, e, n, r) {
  const { h: s, l: o } = pn(e, r), c = zt(e, r, o);
  return { h: Zt(c, t, n, s), l: c | 0 };
}
const N = new Uint32Array(256);
function q(t, e, n, r) {
  let s = N[2 * t], o = N[2 * t + 1], c = N[2 * e], i = N[2 * e + 1], f = N[2 * n], l = N[2 * n + 1], a = N[2 * r], h = N[2 * r + 1];
  ({ h: o, l: s } = Ut(o, s, i, c)), { Dh: h, Dl: a } = { Dh: h ^ o, Dl: a ^ s }, { Dh: h, Dl: a } = { Dh: ke(h, a), Dl: Ne(h) }, { h: l, l: f } = Ut(l, f, h, a), { Bh: i, Bl: c } = { Bh: i ^ l, Bl: c ^ f }, { Bh: i, Bl: c } = { Bh: It(i, c, 24), Bl: Dt(i, c, 24) }, { h: o, l: s } = Ut(o, s, i, c), { Dh: h, Dl: a } = { Dh: h ^ o, Dl: a ^ s }, { Dh: h, Dl: a } = { Dh: It(h, a, 16), Dl: Dt(h, a, 16) }, { h: l, l: f } = Ut(l, f, h, a), { Bh: i, Bl: c } = { Bh: i ^ l, Bl: c ^ f }, { Bh: i, Bl: c } = { Bh: Le(i, c, 63), Bl: Ue(i, c, 63) }, N[2 * t] = s, N[2 * t + 1] = o, N[2 * e] = c, N[2 * e + 1] = i, N[2 * n] = f, N[2 * n + 1] = l, N[2 * r] = a, N[2 * r + 1] = h;
}
function ie(t, e, n, r, s, o, c, i, f, l, a, h, p, y, d, u) {
  q(t, s, f, p), q(e, o, l, y), q(n, c, a, d), q(r, i, h, u), q(t, o, a, u), q(e, c, h, p), q(n, i, f, y), q(r, s, l, d);
}
function At(t, e, n, r, s) {
  for (let o = 0; o < 256; o++)
    N[o] = t[e + o] ^ t[n + o];
  for (let o = 0; o < 128; o += 16)
    ie(o, o + 1, o + 2, o + 3, o + 4, o + 5, o + 6, o + 7, o + 8, o + 9, o + 10, o + 11, o + 12, o + 13, o + 14, o + 15);
  for (let o = 0; o < 16; o += 2)
    ie(o, o + 1, o + 16, o + 17, o + 32, o + 33, o + 48, o + 49, o + 64, o + 65, o + 80, o + 81, o + 96, o + 97, o + 112, o + 113);
  if (s)
    for (let o = 0; o < 256; o++)
      t[r + o] ^= N[o] ^ t[e + o] ^ t[n + o];
  else
    for (let o = 0; o < 256; o++)
      t[r + o] = N[o] ^ t[e + o] ^ t[n + o];
  C(N);
}
function Rt(t, e) {
  const n = _t(t), r = new Uint32Array(1), s = _t(r);
  if (r[0] = e, e <= 64)
    return bt.create({ dkLen: e }).update(s).update(n).digest();
  const o = new Uint8Array(e);
  let c = bt.create({}).update(s).update(n).digest(), i = 0;
  for (o.set(c.subarray(0, 32)), i += 32; e - i > 64; i += 32) {
    const f = bt.create({}).update(c);
    f.digestInto(c), f.destroy(), o.set(c.subarray(0, 32), i);
  }
  return o.set(bt(c, { dkLen: e - i }), i), C(c, r), rt(o);
}
function yn(t, e, n, r, s, o, c = !1) {
  let i;
  t === 0 ? e === 0 ? i = s - 1 : c ? i = e * r + s - 1 : i = e * r + (s == 0 ? -1 : 0) : c ? i = n - r + s - 1 : i = n - r + (s == 0 ? -1 : 0);
  const f = t !== 0 && e !== Et - 1 ? (e + 1) * r : 0, l = i - 1 - Mt(i, Mt(o, o).h).h;
  return (f + l) % n;
}
const Oe = Math.pow(2, 32);
function et(t) {
  return Number.isSafeInteger(t) && t >= 0 && t < Oe;
}
function gn(t) {
  const e = {
    version: 19,
    dkLen: 32,
    maxmem: Oe - 1,
    asyncTick: 10
  };
  for (let [f, l] of Object.entries(t))
    l != null && (e[f] = l);
  const { dkLen: n, p: r, m: s, t: o, version: c, onProgress: i } = e;
  if (!et(n) || n < 4)
    throw new Error("dkLen should be at least 4 bytes");
  if (!et(r) || r < 1 || r >= Math.pow(2, 24))
    throw new Error("p should be 1 <= p < 2^24");
  if (!et(s))
    throw new Error("m should be 0 <= m < 2^32");
  if (!et(o) || o < 1)
    throw new Error("t (iterations) should be 1 <= t < 2^32");
  if (i !== void 0 && typeof i != "function")
    throw new Error("progressCb should be function");
  if (!et(s) || s < 8 * r)
    throw new Error("memory should be at least 8*p bytes");
  if (c !== 16 && c !== 19)
    throw new Error("unknown version=" + c);
  return e;
}
function wn(t, e, n, r) {
  if (t = xt(t), e = xt(e), st(t), st(e), !et(t.length))
    throw new Error("password should be less than 4 GB");
  if (!et(e.length) || e.length < 8)
    throw new Error("salt should be at least 8 bytes and less than 4 GB");
  if (!Object.values(De).includes(n))
    throw new Error("invalid type");
  let { p: s, dkLen: o, m: c, t: i, version: f, key: l, personalization: a, maxmem: h, onProgress: p, asyncTick: y } = gn(r);
  l = se(l), a = se(a);
  const d = bt.create({}), u = new Uint32Array(1), w = _t(u);
  for (let m of [s, o, c, i, f, n])
    u[0] = m, d.update(w);
  for (let m of [t, e, l, a])
    u[0] = m.length, d.update(w).update(m);
  const b = new Uint32Array(18), E = _t(b);
  d.digestInto(E);
  const L = s, _ = 4 * s * Math.floor(c / (Et * s)), k = Math.floor(_ / s), U = Math.floor(k / Et), B = _ * 256;
  if (!et(h) || B > h)
    throw new Error("mem should be less than 2**32, got: maxmem=" + h + ", memused=" + B);
  const S = new Uint32Array(B);
  for (let m = 0; m < s; m++) {
    const T = 256 * k * m;
    b[17] = m, b[16] = 0, S.set(Rt(b, 1024), T), b[16] = 1, S.set(Rt(b, 1024), T + 256);
  }
  let P = () => {
  };
  if (p) {
    const m = i * Et * s * U, T = Math.max(Math.floor(m / 1e4), 1);
    let H = 0;
    P = () => {
      H++, p && (!(H % T) || H === m) && p(H / m);
    };
  }
  return C(u, b), { type: n, mP: _, p: s, t: i, version: f, B: S, laneLen: k, lanes: L, segmentLen: U, dkLen: o, perBlock: P, asyncTick: y };
}
function bn(t, e, n, r) {
  const s = new Uint32Array(256);
  for (let c = 0; c < e; c++)
    for (let i = 0; i < 256; i++)
      s[i] ^= t[256 * (n * c + n - 1) + i];
  const o = _t(Rt(s, r));
  return C(s), o;
}
function En(t, e, n, r, s, o, c, i, f, l, a, h, p) {
  l % c && (a = l - 1);
  let y, d;
  if (h) {
    let E = o % 128;
    E === 0 && (e[268]++, At(e, 256, 2 * 256, 0, !1), At(e, 0, 2 * 256, 0, !1)), y = e[2 * E], d = e[2 * E + 1];
  } else {
    const E = 256 * a;
    y = t[E], d = t[E + 1];
  }
  const u = r === 0 && s === 0 ? n : d % f, w = yn(r, s, c, i, o, y, u == n), b = c * u + w;
  At(t, 256 * a, 256 * b, l * 256, p);
}
async function An(t, e, n, r) {
  const { mP: s, p: o, t: c, version: i, B: f, laneLen: l, lanes: a, segmentLen: h, dkLen: p, perBlock: y, asyncTick: d } = wn(e, n, t, r), u = new Uint32Array(3 * 256);
  u[262] = s, u[264] = c, u[266] = t;
  let w = Date.now();
  for (let b = 0; b < c; b++) {
    const E = b !== 0 && i === 19;
    u[256] = b;
    for (let L = 0; L < Et; L++) {
      u[260] = L;
      const _ = b === 0 && L < 2;
      for (let k = 0; k < o; k++) {
        u[258] = k, u[268] = 0;
        let U = 0;
        b === 0 && L === 0 && (U = 2, _ && (u[268]++, At(u, 256, 2 * 256, 0, !1), At(u, 0, 2 * 256, 0, !1)));
        let B = k * l + L * h + U, S = B % l ? B - 1 : B + l - 1;
        for (let P = U; P < h; P++, B++, S++) {
          y(), En(f, u, k, b, L, P, l, h, a, B, S, _, E);
          const m = Date.now() - w;
          m >= 0 && m < d || (await be(), w += m);
        }
      }
    }
  }
  return C(u), bn(f, o, l, p);
}
const _n = (t, e, n) => An(De.Argon2id, t, e, n);
/*! noble-ciphers - MIT License (c) 2023 Paul Miller (paulmillr.com) */
function Se(t) {
  return t instanceof Uint8Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint8Array";
}
function O(t, ...e) {
  if (!Se(t))
    throw new Error("Uint8Array expected");
  if (e.length > 0 && !e.includes(t.length))
    throw new Error("Uint8Array expected of length " + e + ", got length=" + t.length);
}
function Ot(t, e = !0) {
  if (t.destroyed)
    throw new Error("Hash instance has been destroyed");
  if (e && t.finished)
    throw new Error("Hash#digest() has already been called");
}
function Pe(t, e) {
  O(t);
  const n = e.outputLen;
  if (t.length < n)
    throw new Error("digestInto() expects output buffer of length at least " + n);
}
function xn(t) {
  return new Uint8Array(t.buffer, t.byteOffset, t.byteLength);
}
function K(t) {
  return new Uint32Array(t.buffer, t.byteOffset, Math.floor(t.byteLength / 4));
}
function $(...t) {
  for (let e = 0; e < t.length; e++)
    t[e].fill(0);
}
function Tt(t) {
  return new DataView(t.buffer, t.byteOffset, t.byteLength);
}
const mn = new Uint8Array(new Uint32Array([287454020]).buffer)[0] === 68;
function Ln(t) {
  if (typeof t != "string")
    throw new Error("string expected");
  return new Uint8Array(new TextEncoder().encode(t));
}
function mt(t) {
  if (typeof t == "string")
    t = Ln(t);
  else if (Se(t))
    t = wt(t);
  else
    throw new Error("Uint8Array expected, got " + typeof t);
  return t;
}
function Un(...t) {
  let e = 0;
  for (let r = 0; r < t.length; r++) {
    const s = t[r];
    O(s), e += s.length;
  }
  const n = new Uint8Array(e);
  for (let r = 0, s = 0; r < t.length; r++) {
    const o = t[r];
    n.set(o, s), s += o.length;
  }
  return n;
}
function ve(t, e) {
  if (t.length !== e.length)
    return !1;
  let n = 0;
  for (let r = 0; r < t.length; r++)
    n |= t[r] ^ e[r];
  return n === 0;
}
const Ce = /* @__NO_SIDE_EFFECTS__ */ (t, e) => {
  function n(r, ...s) {
    if (O(r), !mn)
      throw new Error("Non little-endian hardware is not yet supported");
    if (t.nonceLength !== void 0) {
      const a = s[0];
      if (!a)
        throw new Error("nonce / iv required");
      t.varSizeNonce ? O(a) : O(a, t.nonceLength);
    }
    const o = t.tagLength;
    o && s[1] !== void 0 && O(s[1]);
    const c = e(r, ...s), i = (a, h) => {
      if (h !== void 0) {
        if (a !== 2)
          throw new Error("cipher output not supported");
        O(h);
      }
    };
    let f = !1;
    return {
      encrypt(a, h) {
        if (f)
          throw new Error("cannot encrypt() twice with same key + nonce");
        return f = !0, O(a), i(c.encrypt.length, h), c.encrypt(a, h);
      },
      decrypt(a, h) {
        if (O(a), o && a.length < o)
          throw new Error("invalid ciphertext length: smaller than tagLength=" + o);
        return i(c.decrypt.length, h), c.decrypt(a, h);
      }
    };
  }
  return Object.assign(n, t), n;
};
function kn(t, e, n = !0) {
  if (e === void 0)
    return new Uint8Array(t);
  if (e.length !== t)
    throw new Error("invalid output length, expected " + t + ", got: " + e.length);
  if (n && !St(e))
    throw new Error("invalid output, must be aligned");
  return e;
}
function Ft(t, e, n, r) {
  if (typeof t.setBigUint64 == "function")
    return t.setBigUint64(e, n, r);
  const s = BigInt(32), o = BigInt(4294967295), c = Number(n >> s & o), i = Number(n & o), f = 0, l = 4;
  t.setUint32(e + f, c, r), t.setUint32(e + l, i, r);
}
function Nn(t, e, n) {
  const r = new Uint8Array(16), s = Tt(r);
  return Ft(s, 0, BigInt(e), n), Ft(s, 8, BigInt(t), n), r;
}
function St(t) {
  return t.byteOffset % 4 === 0;
}
function wt(t) {
  return Uint8Array.from(t);
}
const W = 16, Xt = /* @__PURE__ */ new Uint8Array(16), R = K(Xt), Bn = 225, In = (t, e, n, r) => {
  const s = r & 1;
  return {
    s3: n << 31 | r >>> 1,
    s2: e << 31 | n >>> 1,
    s1: t << 31 | e >>> 1,
    s0: t >>> 1 ^ Bn << 24 & -(s & 1)
    // reduce % poly
  };
}, V = (t) => (t >>> 0 & 255) << 24 | (t >>> 8 & 255) << 16 | (t >>> 16 & 255) << 8 | t >>> 24 & 255 | 0;
function Dn(t) {
  t.reverse();
  const e = t[15] & 1;
  let n = 0;
  for (let r = 0; r < t.length; r++) {
    const s = t[r];
    t[r] = s >>> 1 | n, n = (s & 1) << 7;
  }
  return t[0] ^= -e & 225, t;
}
const On = (t) => t > 64 * 1024 ? 8 : t > 1024 ? 4 : 2;
class Ke {
  // We select bits per window adaptively based on expectedLength
  constructor(e, n) {
    this.blockLen = W, this.outputLen = W, this.s0 = 0, this.s1 = 0, this.s2 = 0, this.s3 = 0, this.finished = !1, e = mt(e), O(e, 16);
    const r = Tt(e);
    let s = r.getUint32(0, !1), o = r.getUint32(4, !1), c = r.getUint32(8, !1), i = r.getUint32(12, !1);
    const f = [];
    for (let d = 0; d < 128; d++)
      f.push({ s0: V(s), s1: V(o), s2: V(c), s3: V(i) }), { s0: s, s1: o, s2: c, s3: i } = In(s, o, c, i);
    const l = On(n || 1024);
    if (![1, 2, 4, 8].includes(l))
      throw new Error("ghash: invalid window size, expected 2, 4 or 8");
    this.W = l;
    const h = 128 / l, p = this.windowSize = 2 ** l, y = [];
    for (let d = 0; d < h; d++)
      for (let u = 0; u < p; u++) {
        let w = 0, b = 0, E = 0, L = 0;
        for (let _ = 0; _ < l; _++) {
          if (!(u >>> l - _ - 1 & 1))
            continue;
          const { s0: U, s1: B, s2: S, s3: P } = f[l * d + _];
          w ^= U, b ^= B, E ^= S, L ^= P;
        }
        y.push({ s0: w, s1: b, s2: E, s3: L });
      }
    this.t = y;
  }
  _updateBlock(e, n, r, s) {
    e ^= this.s0, n ^= this.s1, r ^= this.s2, s ^= this.s3;
    const { W: o, t: c, windowSize: i } = this;
    let f = 0, l = 0, a = 0, h = 0;
    const p = (1 << o) - 1;
    let y = 0;
    for (const d of [e, n, r, s])
      for (let u = 0; u < 4; u++) {
        const w = d >>> 8 * u & 255;
        for (let b = 8 / o - 1; b >= 0; b--) {
          const E = w >>> o * b & p, { s0: L, s1: _, s2: k, s3: U } = c[y * i + E];
          f ^= L, l ^= _, a ^= k, h ^= U, y += 1;
        }
      }
    this.s0 = f, this.s1 = l, this.s2 = a, this.s3 = h;
  }
  update(e) {
    Ot(this), e = mt(e), O(e);
    const n = K(e), r = Math.floor(e.length / W), s = e.length % W;
    for (let o = 0; o < r; o++)
      this._updateBlock(n[o * 4 + 0], n[o * 4 + 1], n[o * 4 + 2], n[o * 4 + 3]);
    return s && (Xt.set(e.subarray(r * W)), this._updateBlock(R[0], R[1], R[2], R[3]), $(R)), this;
  }
  destroy() {
    const { t: e } = this;
    for (const n of e)
      n.s0 = 0, n.s1 = 0, n.s2 = 0, n.s3 = 0;
  }
  digestInto(e) {
    Ot(this), Pe(e, this), this.finished = !0;
    const { s0: n, s1: r, s2: s, s3: o } = this, c = K(e);
    return c[0] = n, c[1] = r, c[2] = s, c[3] = o, e;
  }
  digest() {
    const e = new Uint8Array(W);
    return this.digestInto(e), this.destroy(), e;
  }
}
class Sn extends Ke {
  constructor(e, n) {
    e = mt(e), O(e);
    const r = Dn(wt(e));
    super(r, n), $(r);
  }
  update(e) {
    e = mt(e), Ot(this);
    const n = K(e), r = e.length % W, s = Math.floor(e.length / W);
    for (let o = 0; o < s; o++)
      this._updateBlock(V(n[o * 4 + 3]), V(n[o * 4 + 2]), V(n[o * 4 + 1]), V(n[o * 4 + 0]));
    return r && (Xt.set(e.subarray(s * W)), this._updateBlock(V(R[3]), V(R[2]), V(R[1]), V(R[0])), $(R)), this;
  }
  digestInto(e) {
    Ot(this), Pe(e, this), this.finished = !0;
    const { s0: n, s1: r, s2: s, s3: o } = this, c = K(e);
    return c[0] = n, c[1] = r, c[2] = s, c[3] = o, e.reverse();
  }
}
function Te(t) {
  const e = (r, s) => t(s, r.length).update(mt(r)).digest(), n = t(new Uint8Array(16), 0);
  return e.outputLen = n.outputLen, e.blockLen = n.blockLen, e.create = (r, s) => t(r, s), e;
}
const ce = Te((t, e) => new Ke(t, e));
Te((t, e) => new Sn(t, e));
const jt = 16, Pn = 4, kt = /* @__PURE__ */ new Uint8Array(jt), vn = 283;
function Yt(t) {
  return t << 1 ^ vn & -(t >> 7);
}
function yt(t, e) {
  let n = 0;
  for (; e > 0; e >>= 1)
    n ^= t & -(e & 1), t = Yt(t);
  return n;
}
const $t = /* @__PURE__ */ (() => {
  const t = new Uint8Array(256);
  for (let n = 0, r = 1; n < 256; n++, r ^= Yt(r))
    t[n] = r;
  const e = new Uint8Array(256);
  e[0] = 99;
  for (let n = 0; n < 255; n++) {
    let r = t[255 - n];
    r |= r << 8, e[t[n]] = (r ^ r >> 4 ^ r >> 5 ^ r >> 6 ^ r >> 7 ^ 99) & 255;
  }
  return $(t), e;
})(), Cn = /* @__PURE__ */ $t.map((t, e) => $t.indexOf(e)), Kn = (t) => t << 24 | t >>> 8, Vt = (t) => t << 8 | t >>> 24, fe = (t) => t << 24 & 4278190080 | t << 8 & 16711680 | t >>> 8 & 65280 | t >>> 24 & 255;
function He(t, e) {
  if (t.length !== 256)
    throw new Error("Wrong sbox length");
  const n = new Uint32Array(256).map((l, a) => e(t[a])), r = n.map(Vt), s = r.map(Vt), o = s.map(Vt), c = new Uint32Array(256 * 256), i = new Uint32Array(256 * 256), f = new Uint16Array(256 * 256);
  for (let l = 0; l < 256; l++)
    for (let a = 0; a < 256; a++) {
      const h = l * 256 + a;
      c[h] = n[l] ^ r[a], i[h] = s[l] ^ o[a], f[h] = t[l] << 8 | t[a];
    }
  return { sbox: t, sbox2: f, T0: n, T1: r, T2: s, T3: o, T01: c, T23: i };
}
const qt = /* @__PURE__ */ He($t, (t) => yt(t, 3) << 24 | t << 16 | t << 8 | yt(t, 2)), Ve = /* @__PURE__ */ He(Cn, (t) => yt(t, 11) << 24 | yt(t, 13) << 16 | yt(t, 9) << 8 | yt(t, 14)), Tn = /* @__PURE__ */ (() => {
  const t = new Uint8Array(16);
  for (let e = 0, n = 1; e < 16; e++, n = Yt(n))
    t[e] = n;
  return t;
})();
function Jt(t) {
  O(t);
  const e = t.length;
  if (![16, 24, 32].includes(e))
    throw new Error("aes: invalid key size, should be 16, 24 or 32, got " + e);
  const { sbox2: n } = qt, r = [];
  St(t) || r.push(t = wt(t));
  const s = K(t), o = s.length, c = (f) => F(n, f, f, f, f), i = new Uint32Array(e + 28);
  i.set(s);
  for (let f = o; f < i.length; f++) {
    let l = i[f - 1];
    f % o === 0 ? l = c(Kn(l)) ^ Tn[f / o - 1] : o > 6 && f % o === 4 && (l = c(l)), i[f] = i[f - o] ^ l;
  }
  return $(...r), i;
}
function Hn(t) {
  const e = Jt(t), n = e.slice(), r = e.length, { sbox2: s } = qt, { T0: o, T1: c, T2: i, T3: f } = Ve;
  for (let l = 0; l < r; l += 4)
    for (let a = 0; a < 4; a++)
      n[l + a] = e[r - l - 4 + a];
  $(e);
  for (let l = 4; l < r - 4; l++) {
    const a = n[l], h = F(s, a, a, a, a);
    n[l] = o[h & 255] ^ c[h >>> 8 & 255] ^ i[h >>> 16 & 255] ^ f[h >>> 24];
  }
  return n;
}
function nt(t, e, n, r, s, o) {
  return t[n << 8 & 65280 | r >>> 8 & 255] ^ e[s >>> 8 & 65280 | o >>> 24 & 255];
}
function F(t, e, n, r, s) {
  return t[e & 255 | n & 65280] | t[r >>> 16 & 255 | s >>> 16 & 65280] << 16;
}
function Pt(t, e, n, r, s) {
  const { sbox2: o, T01: c, T23: i } = qt;
  let f = 0;
  e ^= t[f++], n ^= t[f++], r ^= t[f++], s ^= t[f++];
  const l = t.length / 4 - 2;
  for (let d = 0; d < l; d++) {
    const u = t[f++] ^ nt(c, i, e, n, r, s), w = t[f++] ^ nt(c, i, n, r, s, e), b = t[f++] ^ nt(c, i, r, s, e, n), E = t[f++] ^ nt(c, i, s, e, n, r);
    e = u, n = w, r = b, s = E;
  }
  const a = t[f++] ^ F(o, e, n, r, s), h = t[f++] ^ F(o, n, r, s, e), p = t[f++] ^ F(o, r, s, e, n), y = t[f++] ^ F(o, s, e, n, r);
  return { s0: a, s1: h, s2: p, s3: y };
}
function Me(t, e, n, r, s) {
  const { sbox2: o, T01: c, T23: i } = Ve;
  let f = 0;
  e ^= t[f++], n ^= t[f++], r ^= t[f++], s ^= t[f++];
  const l = t.length / 4 - 2;
  for (let d = 0; d < l; d++) {
    const u = t[f++] ^ nt(c, i, e, s, r, n), w = t[f++] ^ nt(c, i, n, e, s, r), b = t[f++] ^ nt(c, i, r, n, e, s), E = t[f++] ^ nt(c, i, s, r, n, e);
    e = u, n = w, r = b, s = E;
  }
  const a = t[f++] ^ F(o, e, s, r, n), h = t[f++] ^ F(o, n, e, s, r), p = t[f++] ^ F(o, r, n, e, s), y = t[f++] ^ F(o, s, r, n, e);
  return { s0: a, s1: h, s2: p, s3: y };
}
function Nt(t, e, n, r, s) {
  O(n, jt), O(r), s = kn(r.length, s);
  const o = n, c = K(o), i = Tt(o), f = K(r), l = K(s), a = e ? 0 : 12, h = r.length;
  let p = i.getUint32(a, e), { s0: y, s1: d, s2: u, s3: w } = Pt(t, c[0], c[1], c[2], c[3]);
  for (let E = 0; E + 4 <= f.length; E += 4)
    l[E + 0] = f[E + 0] ^ y, l[E + 1] = f[E + 1] ^ d, l[E + 2] = f[E + 2] ^ u, l[E + 3] = f[E + 3] ^ w, p = p + 1 >>> 0, i.setUint32(a, p, e), { s0: y, s1: d, s2: u, s3: w } = Pt(t, c[0], c[1], c[2], c[3]);
  const b = jt * Math.floor(f.length / Pn);
  if (b < h) {
    const E = new Uint32Array([y, d, u, w]), L = xn(E);
    for (let _ = b, k = 0; _ < h; _++, k++)
      s[_] = r[_] ^ L[k];
    $(E);
  }
  return s;
}
function Vn(t, e, n, r, s) {
  const o = s ? s.length : 0, c = t.create(n, r.length + o);
  s && c.update(s);
  const i = Nn(8 * r.length, 8 * o, e);
  c.update(r), c.update(i);
  const f = c.digest();
  return $(i), f;
}
const Mn = /* @__PURE__ */ Ce({ blockSize: 16, nonceLength: 12, tagLength: 16, varSizeNonce: !0 }, function(e, n, r) {
  if (n.length < 8)
    throw new Error("aes/gcm: invalid nonce length");
  const s = 16;
  function o(i, f, l) {
    const a = Vn(ce, !1, i, l, r);
    for (let h = 0; h < f.length; h++)
      a[h] ^= f[h];
    return a;
  }
  function c() {
    const i = Jt(e), f = kt.slice(), l = kt.slice();
    if (Nt(i, !1, l, l, f), n.length === 12)
      l.set(n);
    else {
      const h = kt.slice(), p = Tt(h);
      Ft(p, 8, BigInt(n.length * 8), !1);
      const y = ce.create(f).update(n).update(h);
      y.digestInto(l), y.destroy();
    }
    const a = Nt(i, !1, l, kt);
    return { xk: i, authKey: f, counter: l, tagMask: a };
  }
  return {
    encrypt(i) {
      const { xk: f, authKey: l, counter: a, tagMask: h } = c(), p = new Uint8Array(i.length + s), y = [f, l, a, h];
      St(i) || y.push(i = wt(i)), Nt(f, !1, a, i, p.subarray(0, i.length));
      const d = o(l, h, p.subarray(0, p.length - s));
      return y.push(d), p.set(d, i.length), $(...y), p;
    },
    decrypt(i) {
      const { xk: f, authKey: l, counter: a, tagMask: h } = c(), p = [f, l, h, a];
      St(i) || p.push(i = wt(i));
      const y = i.subarray(0, -s), d = i.subarray(-s), u = o(l, h, y);
      if (p.push(u), !ve(u, d))
        throw new Error("aes/gcm: invalid ghash tag");
      const w = Nt(f, !1, a, y);
      return $(...p), w;
    }
  };
});
function Re(t) {
  return t instanceof Uint32Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint32Array";
}
function Rn(t, e) {
  if (O(e, 16), !Re(t))
    throw new Error("_encryptBlock accepts result of expandKeyLE");
  const n = K(e);
  let { s0: r, s1: s, s2: o, s3: c } = Pt(t, n[0], n[1], n[2], n[3]);
  return n[0] = r, n[1] = s, n[2] = o, n[3] = c, e;
}
function Fn(t, e) {
  if (O(e, 16), !Re(t))
    throw new Error("_decryptBlock accepts result of expandKeyLE");
  const n = K(e);
  let { s0: r, s1: s, s2: o, s3: c } = Me(t, n[0], n[1], n[2], n[3]);
  return n[0] = r, n[1] = s, n[2] = o, n[3] = c, e;
}
const le = {
  /*
  High-level pseudocode:
  ```
  A: u64 = IV
  out = []
  for (let i=0, ctr = 0; i<6; i++) {
    for (const chunk of chunks(plaintext, 8)) {
      A ^= swapEndianess(ctr++)
      [A, res] = chunks(encrypt(A || chunk), 8);
      out ||= res
    }
  }
  out = A || out
  ```
  Decrypt is the same, but reversed.
  */
  encrypt(t, e) {
    if (e.length >= 2 ** 32)
      throw new Error("plaintext should be less than 4gb");
    const n = Jt(t);
    if (e.length === 16)
      Rn(n, e);
    else {
      const r = K(e);
      let s = r[0], o = r[1];
      for (let c = 0, i = 1; c < 6; c++)
        for (let f = 2; f < r.length; f += 2, i++) {
          const { s0: l, s1: a, s2: h, s3: p } = Pt(n, s, o, r[f], r[f + 1]);
          s = l, o = a ^ fe(i), r[f] = h, r[f + 1] = p;
        }
      r[0] = s, r[1] = o;
    }
    n.fill(0);
  },
  decrypt(t, e) {
    if (e.length - 8 >= 2 ** 32)
      throw new Error("ciphertext should be less than 4gb");
    const n = Hn(t), r = e.length / 8 - 1;
    if (r === 1)
      Fn(n, e);
    else {
      const s = K(e);
      let o = s[0], c = s[1];
      for (let i = 0, f = r * 6; i < 6; i++)
        for (let l = r * 2; l >= 1; l -= 2, f--) {
          c ^= fe(f);
          const { s0: a, s1: h, s2: p, s3: y } = Me(n, o, c, s[l], s[l + 1]);
          o = a, c = h, s[l] = p, s[l + 1] = y;
        }
      s[0] = o, s[1] = c;
    }
    n.fill(0);
  }
}, he = /* @__PURE__ */ new Uint8Array(8).fill(166), jn = /* @__PURE__ */ Ce({ blockSize: 8 }, (t) => ({
  encrypt(e) {
    if (!e.length || e.length % 8 !== 0)
      throw new Error("invalid plaintext length");
    if (e.length === 8)
      throw new Error("8-byte keys not allowed in AESKW, use AESKWP instead");
    const n = Un(he, e);
    return le.encrypt(t, n), n;
  },
  decrypt(e) {
    if (e.length % 8 !== 0 || e.length < 24)
      throw new Error("invalid ciphertext length");
    const n = wt(e);
    if (le.decrypt(t, n), !ve(n.subarray(0, 8), he))
      throw new Error("integrity check failed");
    return n.subarray(0, 8).fill(0), n.subarray(8);
  }
})), vt = "kdna.envelope.aead", Ct = "0.1.0", $n = ["scrypt-sha256", "argon2id"], Gn = [
  "profile",
  "profile_version",
  "alg",
  "key_wrapping",
  "kdf_profile",
  "key_slots",
  "iv",
  "tag",
  "ciphertext"
], Wn = ["slot", "kdf_profile", "kdf_params", "wrap", "wrapped_key"], zn = new TextDecoder("utf-8", { fatal: !0 }), Qt = new TextEncoder();
class Kt extends Error {
  constructor(e, n, r) {
    super(n), this.name = "EnvelopeError", this.code = e, r !== void 0 && (this.field = r);
  }
}
function x(t, e, n) {
  throw new Kt(t, e, n);
}
function Zn(t) {
  let e = "";
  for (let r = 0; r < t.length; r += 32768)
    e += String.fromCharCode.apply(null, t.subarray(r, r + 32768));
  return btoa(e);
}
function j(t, e, n, r = "KDNA_ENVELOPE_FIELD_LENGTH") {
  let s = null;
  if (typeof t == "string")
    try {
      const o = atob(t);
      s = Uint8Array.from(o, (c) => c.charCodeAt(0));
    } catch {
      s = null;
    }
  return (!s || Zn(s) !== t || n !== void 0 && s.length !== n) && x(
    r,
    `${e} must be canonical base64${n === void 0 ? "" : ` of ${n} bytes`}`,
    e
  ), s;
}
function Gt(t) {
  $n.includes(t) || x("KDNA_KDF_UNSUPPORTED", `Unsupported KDF profile: ${String(t)}`);
}
function Fe(t) {
  Gt(t?.kdf_profile);
  const e = t.kdf_params, n = t.kdf_profile === "scrypt-sha256" ? { N: 32768, r: 8, p: 1 } : { t: 3, m: 65536, p: 4, dkLen: 32 }, r = [...Object.keys(n), "salt"];
  (!e || typeof e != "object" || Array.isArray(e) || Object.keys(e).length !== r.length || Object.keys(e).some((s) => !r.includes(s)) || Object.entries(n).some(([s, o]) => e[s] !== o)) && x("KDNA_KDF_PARAMS_INVALID", `Invalid fixed parameters for ${t.kdf_profile}`), j(e.salt, "salt", 16, "KDNA_KDF_PARAMS_INVALID");
}
function Xn(t) {
  if (Object.keys(t).some((e) => !Gn.includes(e))) return !1;
  for (const e of t.key_slots)
    if (e === null || typeof e != "object" || Array.isArray(e) || Object.keys(e).some((n) => !Wn.includes(n)) || typeof e.slot != "string" || e.slot.length === 0) return !1;
  return !0;
}
function je(t, { slotIndex: e = 0 } = {}) {
  t?.profile !== vt && x(
    "KDNA_ENVELOPE_PROFILE_UNSUPPORTED",
    `Unsupported profile: ${String(t?.profile)}; supported: ${vt}`
  ), t.profile_version !== Ct && x(
    "KDNA_ENVELOPE_VERSION_UNSUPPORTED",
    `Unsupported profile version: ${String(t.profile_version)}; supported: ${Ct}`
  ), t.alg !== "AES-256-GCM" && x("KDNA_ENVELOPE_ALG_UNSUPPORTED", "Only AES-256-GCM is supported"), t.key_wrapping !== "AES-256-KW" && x("KDNA_ENVELOPE_WRAP_UNSUPPORTED", "Only AES-256-KW is supported"), (!Array.isArray(t.key_slots) || t.key_slots.length === 0 || !Number.isInteger(e) || e < 0 || e >= t.key_slots.length) && x("KDNA_ENVELOPE_NO_SLOTS", "No key slot exists at the selected index"), Gt(t.kdf_profile);
  for (const r of t.key_slots) Gt(r?.kdf_profile);
  t.kdf_profile !== t.key_slots[0].kdf_profile && x("KDNA_ENVELOPE_KDF_MISMATCH", "Envelope KDF must match the primary key slot"), j(t.iv, "iv", 12), j(t.tag, "tag", 16), j(t.ciphertext, "ciphertext");
  for (const r of t.key_slots)
    r.wrap !== "AES-256-KW" && x("KDNA_ENVELOPE_WRAP_UNSUPPORTED", "Only AES-256-KW slot wrapping is supported"), j(r.wrapped_key, "wrapped_key", 40), Fe(r);
  Xn(t) || x("KDNA_ENVELOPE_SHAPE_INVALID", "Envelope does not match the RFC-0018 schema");
  const n = t.key_slots[e];
  return { slot: n, selection: { slotIndex: e, slot: n.slot, kdf_profile: n.kdf_profile } };
}
async function Yn(t, e, { capabilities: n = { argon2id: !0 } } = {}) {
  Fe(e), typeof t != "string" && x("KDNA_KDF_PARAMS_INVALID", "The supplied password must be a UTF-8 string");
  const r = Qt.encode(t), s = j(e.kdf_params.salt, "salt", 16, "KDNA_KDF_PARAMS_INVALID");
  if (e.kdf_profile === "scrypt-sha256") {
    const { N: l, r: a, p: h } = e.kdf_params;
    return ln(r, s, { N: l, r: a, p: h, dkLen: 32, maxmem: 128 * 1024 * 1024 });
  }
  n.argon2id || x("KDNA_KDF_UNSUPPORTED", "argon2id is unsupported in this build");
  const { t: o, m: c, p: i, dkLen: f } = e.kdf_params;
  return _n(r, s, { t: o, m: c, p: i, dkLen: f });
}
function qn(t) {
  const e = [
    vt,
    Ct,
    t.asset_uid,
    t.asset_id,
    t.asset_version,
    t.entry_path,
    t.access_mode,
    t.entitlement_profile
  ];
  return e.some((n) => typeof n != "string") && x("KDNA_ENVELOPE_SHAPE_INVALID", "AAD context fields must all be strings"), Qt.encode(e.join(`
`));
}
function Jn(t, e) {
  (!(t instanceof Uint8Array) || t.length !== 32) && x("KDNA_ENVELOPE_FIELD_LENGTH", "KEK must be 32 bytes", "kek");
  let n;
  try {
    n = jn(t).decrypt(e);
  } catch {
    x("KDNA_KW_INTEGRITY", "AES-256-KW integrity check failed");
  }
  return t.fill(0), Uint8Array.from(n);
}
async function Qn({
  envelope: t,
  password: e,
  context: n,
  aad: r,
  slotIndex: s = 0,
  capabilities: o = { argon2id: !0 },
  now: c = Date.now
}) {
  t instanceof ArrayBuffer && (t = new Uint8Array(t)), t instanceof Uint8Array && (t = $e(t));
  const { slot: i, selection: f } = je(t, { slotIndex: s }), l = typeof r == "string" ? Qt.encode(r) : qn(n ?? {}), a = await Yn(e, i, { capabilities: o }), h = Jn(a, j(i.wrapped_key, "wrapped_key", 40)), p = j(t.iv, "iv", 12), y = j(t.tag, "tag", 16), d = j(t.ciphertext, "ciphertext"), u = new Uint8Array(d.length + y.length);
  u.set(d, 0), u.set(y, d.length);
  let w;
  try {
    w = Uint8Array.from(Mn(h, p, l).decrypt(u));
  } catch {
    x("KDNA_GCM_AUTH_FAILED", "AES-256-GCM authentication failed");
  } finally {
    h.fill(0);
  }
  return {
    plaintext: w,
    observation: {
      kind: "consumer_unlock_observation",
      profile: vt,
      profile_version: Ct,
      selection: f,
      checked_at_ms: c(),
      proof: "observation_not_authority"
    }
  };
}
const ae = 8 * 1024 * 1024, ue = 1e5, tr = 16;
function $e(t) {
  (!(t instanceof Uint8Array) || t.length === 0 || t.length > ae) && x("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR envelope must be a non-empty bounded byte string");
  const e = t;
  let n = 0, r = 0;
  function s(i, f) {
    if (i.length !== f.length) return i.length - f.length;
    for (let l = 0; l < i.length; l += 1)
      if (i[l] !== f[l]) return i[l] - f[l];
    return 0;
  }
  function o(i) {
    r += 1, (r > ue || i > tr || n >= e.length) && x("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR exceeds the frozen envelope domain");
    const f = e[n];
    n += 1;
    const l = f >> 5, a = f & 31;
    (![0, 3, 4, 5].includes(l) || a > 27) && x("KDNA_ENVELOPE_SHAPE_INVALID", "Unsupported CBOR item in the envelope domain");
    let h = a;
    if (a >= 24) {
      const d = 2 ** (a - 24);
      n + d > e.length && x("KDNA_ENVELOPE_SHAPE_INVALID", "Truncated CBOR"), h = 0;
      for (let u = 0; u < d; u += 1) h = h * 256 + e[n + u];
      n += d, (!Number.isSafeInteger(h) || h < (d === 1 ? 24 : 2 ** (8 * (d / 2)))) && x("KDNA_ENVELOPE_SHAPE_INVALID", "Non-minimal CBOR head");
    }
    if (l === 0) return h;
    if (l === 3) {
      (h > ae || n + h > e.length) && x("KDNA_ENVELOPE_SHAPE_INVALID", "Truncated CBOR text");
      let d;
      try {
        d = zn.decode(e.subarray(n, n + h));
      } catch {
        x("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR text must be valid UTF-8");
      }
      return n += h, d;
    }
    if (h > ue && x("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR container exceeds the frozen envelope domain"), l === 4) return Array.from({ length: h }, () => o(i + 1));
    const p = {};
    let y = null;
    for (let d = 0; d < h; d += 1) {
      const u = n, w = o(i + 1), b = e.subarray(u, n);
      (typeof w != "string" || Object.hasOwn(p, w) || y !== null && s(y, b) >= 0) && x("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR map keys must be unique text in canonical order"), y = b, Object.defineProperty(p, w, {
        value: o(i + 1),
        enumerable: !0,
        writable: !0,
        configurable: !0
      });
    }
    return p;
  }
  const c = o(0);
  return n !== e.length && x("KDNA_ENVELOPE_SHAPE_INVALID", "Trailing CBOR bytes"), c;
}
const er = "READER_CONTAINER_INVALID", nr = "kdna.json", de = "payload.kdnab", rr = 67324752, or = 33639248, sr = 101010256, Ge = new TextDecoder("utf-8", { fatal: !0 });
function D(t) {
  throw new Kt(er, t);
}
function te(t) {
  return t instanceof Uint8Array && t.length > 3 && t[0] === 80 && t[1] === 75 && t[2] === 3 && t[3] === 4;
}
const J = (t, e) => t[e] | t[e + 1] << 8, Q = (t, e) => (t[e] | t[e + 1] << 8 | t[e + 2] << 16 | t[e + 3] << 24) >>> 0;
function ir(t) {
  te(t) || D("Not a .kdna container archive");
  let e = -1;
  const n = Math.max(0, t.length - 65557);
  for (let f = t.length - 22; f >= n; f -= 1)
    if (Q(t, f) === sr) {
      e = f;
      break;
    }
  e < 0 && D("Container is missing its central directory");
  const r = J(t, e + 10), s = Q(t, e + 12), o = Q(t, e + 16);
  (r === 65535 || s === 4294967295 || o === 4294967295) && D("Zip64 containers are not supported"), (o + s > t.length || r === 0) && D("Container central directory is out of bounds");
  const c = /* @__PURE__ */ new Map();
  let i = o;
  for (let f = 0; f < r; f += 1) {
    (i + 46 > t.length || Q(t, i) !== or) && D("Container central directory is malformed");
    const l = J(t, i + 8), a = J(t, i + 10), h = Q(t, i + 20), p = Q(t, i + 24), y = J(t, i + 28), d = J(t, i + 30), u = J(t, i + 32), w = Q(t, i + 42);
    l & 9 && D("Encrypted or streamed container members are not supported"), a !== 0 && D("Container member compression is not supported"), i + 46 + y + d + u > t.length && D("Container member name is out of bounds");
    let b;
    try {
      b = Ge.decode(t.subarray(i + 46, i + 46 + y));
    } catch {
      D("Container member name is not valid UTF-8");
    }
    i += 46 + y + d + u, (w + 30 > t.length || Q(t, w) !== rr) && D("Container member header is out of bounds");
    const E = J(t, w + 26), L = J(t, w + 28), _ = w + 30 + E + L;
    (_ + h > t.length || h !== p) && D("Container member data is out of bounds"), c.has(b) || c.set(b, Uint8Array.from(t.subarray(_, _ + h)));
  }
  return c;
}
function We(t) {
  const e = ir(t), n = e.get(nr);
  n || D("Container is missing kdna.json");
  const r = e.get(de);
  r || D("Container is missing payload.kdnab");
  let s;
  try {
    s = JSON.parse(Ge.decode(n));
  } catch {
    D("Container manifest is not valid UTF-8 JSON");
  }
  (!s || typeof s != "object" || Array.isArray(s)) && D("Container manifest is not an object");
  const o = s.encryption;
  if ((s.payload?.encrypted !== !0 || !o || typeof o != "object" || Array.isArray(o) || s.access !== "licensed" || typeof s.asset_uid != "string") && D("Container manifest does not declare an unlockable protected payload"), o.profile !== "kdna.envelope.aead")
    throw new Kt(
      "KDNA_ENVELOPE_PROFILE_UNSUPPORTED",
      `Unsupported protection profile: ${String(o.profile)}`
    );
  if (o.profile_version !== "0.1.0")
    throw new Kt(
      "KDNA_ENVELOPE_VERSION_UNSUPPORTED",
      `Unsupported protection profile version: ${String(o.profile_version)}`
    );
  return (JSON.stringify(o.encrypted_entries) !== '["payload.kdnab"]' || s.entitlement?.profile !== "password") && D("Container manifest declares an unsupported protected entry set or entitlement"), (typeof s.asset_id != "string" || typeof s.version != "string") && D("Container manifest identity fields are incomplete"), {
    envelopeBytes: r,
    manifest: s,
    context: {
      asset_uid: s.asset_uid,
      asset_id: s.asset_id,
      asset_version: s.version,
      entry_path: de,
      access_mode: "licensed",
      entitlement_profile: "password"
    }
  };
}
function cr(t) {
  let e = t, n = null;
  if (te(t)) {
    const o = We(t);
    e = o.envelopeBytes, n = o.context;
  }
  const r = $e(e);
  return je(r, { slotIndex: 0 }), { slots: r.key_slots.map((o, c) => ({
    slotIndex: c,
    slot: o.slot,
    kdf_profile: o.kdf_profile
  })), context: n };
}
function fr({ capabilities: t = { argon2id: !0 } } = {}) {
  return Object.freeze({
    async unlockAsset({ envelopeBytes: e, password: n, context: r = null, slotIndex: s = 0 }) {
      let o = e, c = r;
      if (te(e)) {
        const i = We(e);
        o = i.envelopeBytes, c = i.context;
      }
      return Qn({ envelope: o, password: n, context: c, slotIndex: s, capabilities: t });
    },
    async inspect({ envelopeBytes: e }) {
      return cr(e);
    }
  });
}
export {
  Kt as EnvelopeError,
  Zn as bytesToBase64,
  fr as createUnlockAdapter,
  $e as decodeEnvelopeCbor,
  Yn as deriveKek,
  cr as inspectUnlock,
  te as isContainerBytes,
  We as locateProtectedEntry,
  ir as readContainerMembers,
  Qn as unlockPayload,
  je as validateEnvelope
};
