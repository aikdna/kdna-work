/*! noble-hashes - MIT License (c) 2022 Paul Miller (paulmillr.com) */
function bn(t) {
  return t instanceof Uint8Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint8Array";
}
function M(t) {
  if (!Number.isSafeInteger(t) || t < 0)
    throw new Error("positive integer expected, got " + t);
}
function gt(t, ...e) {
  if (!bn(t))
    throw new Error("Uint8Array expected");
  if (e.length > 0 && !e.includes(t.length))
    throw new Error("Uint8Array expected of length " + e + ", got length=" + t.length);
}
function Pe(t) {
  if (typeof t != "function" || typeof t.create != "function")
    throw new Error("Hash should be wrapped by utils.createHasher");
  M(t.outputLen), M(t.blockLen);
}
function xt(t, e = !0) {
  if (t.destroyed)
    throw new Error("Hash instance has been destroyed");
  if (e && t.finished)
    throw new Error("Hash#digest() has already been called");
}
function Be(t, e) {
  gt(t);
  const n = e.outputLen;
  if (t.length < n)
    throw new Error("digestInto() expects output buffer of length at least " + n);
}
function Ot(t) {
  return new Uint8Array(t.buffer, t.byteOffset, t.byteLength);
}
function pt(t) {
  return new Uint32Array(t.buffer, t.byteOffset, Math.floor(t.byteLength / 4));
}
function V(...t) {
  for (let e = 0; e < t.length; e++)
    t[e].fill(0);
}
function vt(t) {
  return new DataView(t.buffer, t.byteOffset, t.byteLength);
}
function q(t, e) {
  return t << 32 - e | t >>> e;
}
function T(t, e) {
  return t << e | t >>> 32 - e >>> 0;
}
const Ke = new Uint8Array(new Uint32Array([287454020]).buffer)[0] === 68;
function ve(t) {
  return t << 24 & 4278190080 | t << 8 & 16711680 | t >>> 8 & 65280 | t >>> 24 & 255;
}
const it = Ke ? (t) => t : (t) => ve(t);
function mn(t) {
  for (let e = 0; e < t.length; e++)
    t[e] = ve(t[e]);
  return t;
}
const ut = Ke ? (t) => t : mn, Re = async () => {
};
async function Ae(t, e, n) {
  let o = Date.now();
  for (let i = 0; i < t; i++) {
    n(i);
    const r = Date.now() - o;
    r >= 0 && r < e || (await Re(), o += r);
  }
}
function He(t) {
  if (typeof t != "string")
    throw new Error("string expected");
  return new Uint8Array(new TextEncoder().encode(t));
}
function Et(t) {
  return typeof t == "string" && (t = He(t)), gt(t), t;
}
function Ut(t) {
  return typeof t == "string" && (t = He(t)), gt(t), t;
}
function Me(t, e) {
  if (e !== void 0 && {}.toString.call(e) !== "[object Object]")
    throw new Error("options should be object or undefined");
  return Object.assign(t, e);
}
class ne {
}
function xn(t) {
  const e = (o) => t().update(Et(o)).digest(), n = t();
  return e.outputLen = n.outputLen, e.blockLen = n.blockLen, e.create = () => t(), e;
}
function wn(t) {
  const e = (o, i) => t(i).update(Et(o)).digest(), n = t({});
  return e.outputLen = n.outputLen, e.blockLen = n.blockLen, e.create = (o) => t(o), e;
}
class Ve extends ne {
  constructor(e, n) {
    super(), this.finished = !1, this.destroyed = !1, Pe(e);
    const o = Et(n);
    if (this.iHash = e.create(), typeof this.iHash.update != "function")
      throw new Error("Expected instance of class which extends utils.Hash");
    this.blockLen = this.iHash.blockLen, this.outputLen = this.iHash.outputLen;
    const i = this.blockLen, r = new Uint8Array(i);
    r.set(o.length > i ? e.create().update(o).digest() : o);
    for (let s = 0; s < r.length; s++)
      r[s] ^= 54;
    this.iHash.update(r), this.oHash = e.create();
    for (let s = 0; s < r.length; s++)
      r[s] ^= 106;
    this.oHash.update(r), V(r);
  }
  update(e) {
    return xt(this), this.iHash.update(e), this;
  }
  digestInto(e) {
    xt(this), gt(e, this.outputLen), this.finished = !0, this.iHash.digestInto(e), this.oHash.update(e), this.oHash.digestInto(e), this.destroy();
  }
  digest() {
    const e = new Uint8Array(this.oHash.outputLen);
    return this.digestInto(e), e;
  }
  _cloneInto(e) {
    e || (e = Object.create(Object.getPrototypeOf(this), {}));
    const { oHash: n, iHash: o, finished: i, destroyed: r, blockLen: s, outputLen: c } = this;
    return e = e, e.finished = i, e.destroyed = r, e.blockLen = s, e.outputLen = c, e.oHash = n._cloneInto(e.oHash), e.iHash = o._cloneInto(e.iHash), e;
  }
  clone() {
    return this._cloneInto();
  }
  destroy() {
    this.destroyed = !0, this.oHash.destroy(), this.iHash.destroy();
  }
}
const Fe = (t, e, n) => new Ve(t, e).update(n).digest();
Fe.create = (t, e) => new Ve(t, e);
function Ln(t, e, n, o) {
  Pe(t);
  const i = Me({ dkLen: 32, asyncTick: 10 }, o), { c: r, dkLen: s, asyncTick: c } = i;
  if (M(r), M(s), M(c), r < 1)
    throw new Error("iterations (c) should be >= 1");
  const f = Ut(e), l = Ut(n), h = new Uint8Array(s), a = Fe.create(t, f), d = a._cloneInto().update(l);
  return { c: r, dkLen: s, asyncTick: c, DK: h, PRF: a, PRFSalt: d };
}
function Dn(t, e, n, o, i) {
  return t.destroy(), e.destroy(), o && o.destroy(), V(i), n;
}
function Ce(t, e, n, o) {
  const { c: i, dkLen: r, DK: s, PRF: c, PRFSalt: f } = Ln(t, e, n, o);
  let l;
  const h = new Uint8Array(4), a = vt(h), d = new Uint8Array(c.outputLen);
  for (let y = 1, p = 0; p < r; y++, p += c.outputLen) {
    const u = s.subarray(p, p + c.outputLen);
    a.setInt32(0, y, !1), (l = f._cloneInto(l)).update(h).digestInto(d), u.set(d.subarray(0, u.length));
    for (let E = 1; E < i; E++) {
      c._cloneInto(l).update(d).digestInto(d);
      for (let g = 0; g < u.length; g++)
        u[g] ^= d[g];
    }
  }
  return Dn(c, f, s, l, d);
}
function Nn(t, e, n, o) {
  if (typeof t.setBigUint64 == "function")
    return t.setBigUint64(e, n, o);
  const i = BigInt(32), r = BigInt(4294967295), s = Number(n >> i & r), c = Number(n & r), f = o ? 4 : 0, l = o ? 0 : 4;
  t.setUint32(e + f, s, o), t.setUint32(e + l, c, o);
}
function In(t, e, n) {
  return t & e ^ ~t & n;
}
function On(t, e, n) {
  return t & e ^ t & n ^ e & n;
}
class Un extends ne {
  constructor(e, n, o, i) {
    super(), this.finished = !1, this.length = 0, this.pos = 0, this.destroyed = !1, this.blockLen = e, this.outputLen = n, this.padOffset = o, this.isLE = i, this.buffer = new Uint8Array(e), this.view = vt(this.buffer);
  }
  update(e) {
    xt(this), e = Et(e), gt(e);
    const { view: n, buffer: o, blockLen: i } = this, r = e.length;
    for (let s = 0; s < r; ) {
      const c = Math.min(i - this.pos, r - s);
      if (c === i) {
        const f = vt(e);
        for (; i <= r - s; s += i)
          this.process(f, s);
        continue;
      }
      o.set(e.subarray(s, s + c), this.pos), this.pos += c, s += c, this.pos === i && (this.process(n, 0), this.pos = 0);
    }
    return this.length += e.length, this.roundClean(), this;
  }
  digestInto(e) {
    xt(this), Be(e, this), this.finished = !0;
    const { buffer: n, view: o, blockLen: i, isLE: r } = this;
    let { pos: s } = this;
    n[s++] = 128, V(this.buffer.subarray(s)), this.padOffset > i - s && (this.process(o, 0), s = 0);
    for (let a = s; a < i; a++)
      n[a] = 0;
    Nn(o, i - 8, BigInt(this.length * 8), r), this.process(o, 0);
    const c = vt(e), f = this.outputLen;
    if (f % 4)
      throw new Error("_sha2: outputLen should be aligned to 32bit");
    const l = f / 4, h = this.get();
    if (l > h.length)
      throw new Error("_sha2: outputLen bigger than state");
    for (let a = 0; a < l; a++)
      c.setUint32(4 * a, h[a], r);
  }
  digest() {
    const { buffer: e, outputLen: n } = this;
    this.digestInto(e);
    const o = e.slice(0, n);
    return this.destroy(), o;
  }
  _cloneInto(e) {
    e || (e = new this.constructor()), e.set(...this.get());
    const { blockLen: n, buffer: o, length: i, finished: r, destroyed: s, pos: c } = this;
    return e.destroyed = s, e.finished = r, e.length = i, e.pos = c, i % n && e.buffer.set(o), e;
  }
  clone() {
    return this._cloneInto();
  }
}
const ct = /* @__PURE__ */ Uint32Array.from([
  1779033703,
  3144134277,
  1013904242,
  2773480762,
  1359893119,
  2600822924,
  528734635,
  1541459225
]), Tt = /* @__PURE__ */ BigInt(2 ** 32 - 1), _e = /* @__PURE__ */ BigInt(32);
function kn(t, e = !1) {
  return e ? { h: Number(t & Tt), l: Number(t >> _e & Tt) } : { h: Number(t >> _e & Tt) | 0, l: Number(t & Tt) | 0 };
}
const Rt = (t, e, n) => t >>> n | e << 32 - n, Ht = (t, e, n) => t << 32 - n | e >>> n, $e = (t, e, n) => t << 64 - n | e >>> n - 32, je = (t, e, n) => t >>> n - 32 | e << 64 - n, Ge = (t, e) => e, ze = (t, e) => t;
function We(t, e, n, o) {
  const i = (e >>> 0) + (o >>> 0);
  return { h: t + n + (i / 2 ** 32 | 0) | 0, l: i | 0 };
}
const oe = (t, e, n) => (t >>> 0) + (e >>> 0) + (n >>> 0), re = (t, e, n, o) => e + n + o + (t / 2 ** 32 | 0) | 0, Tn = /* @__PURE__ */ Uint32Array.from([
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
]), ft = /* @__PURE__ */ new Uint32Array(64);
class Sn extends Un {
  constructor(e = 32) {
    super(64, e, 8, !1), this.A = ct[0] | 0, this.B = ct[1] | 0, this.C = ct[2] | 0, this.D = ct[3] | 0, this.E = ct[4] | 0, this.F = ct[5] | 0, this.G = ct[6] | 0, this.H = ct[7] | 0;
  }
  get() {
    const { A: e, B: n, C: o, D: i, E: r, F: s, G: c, H: f } = this;
    return [e, n, o, i, r, s, c, f];
  }
  // prettier-ignore
  set(e, n, o, i, r, s, c, f) {
    this.A = e | 0, this.B = n | 0, this.C = o | 0, this.D = i | 0, this.E = r | 0, this.F = s | 0, this.G = c | 0, this.H = f | 0;
  }
  process(e, n) {
    for (let a = 0; a < 16; a++, n += 4)
      ft[a] = e.getUint32(n, !1);
    for (let a = 16; a < 64; a++) {
      const d = ft[a - 15], y = ft[a - 2], p = q(d, 7) ^ q(d, 18) ^ d >>> 3, u = q(y, 17) ^ q(y, 19) ^ y >>> 10;
      ft[a] = u + ft[a - 7] + p + ft[a - 16] | 0;
    }
    let { A: o, B: i, C: r, D: s, E: c, F: f, G: l, H: h } = this;
    for (let a = 0; a < 64; a++) {
      const d = q(c, 6) ^ q(c, 11) ^ q(c, 25), y = h + d + In(c, f, l) + Tn[a] + ft[a] | 0, u = (q(o, 2) ^ q(o, 13) ^ q(o, 22)) + On(o, i, r) | 0;
      h = l, l = f, f = c, c = s + y | 0, s = r, r = i, i = o, o = y + u | 0;
    }
    o = o + this.A | 0, i = i + this.B | 0, r = r + this.C | 0, s = s + this.D | 0, c = c + this.E | 0, f = f + this.F | 0, l = l + this.G | 0, h = h + this.H | 0, this.set(o, i, r, s, c, f, l, h);
  }
  roundClean() {
    V(ft);
  }
  destroy() {
    this.set(0, 0, 0, 0, 0, 0, 0, 0), V(this.buffer);
  }
}
const Xe = /* @__PURE__ */ xn(() => new Sn());
function be(t, e, n, o, i, r) {
  let s = t[e++] ^ n[o++], c = t[e++] ^ n[o++], f = t[e++] ^ n[o++], l = t[e++] ^ n[o++], h = t[e++] ^ n[o++], a = t[e++] ^ n[o++], d = t[e++] ^ n[o++], y = t[e++] ^ n[o++], p = t[e++] ^ n[o++], u = t[e++] ^ n[o++], E = t[e++] ^ n[o++], g = t[e++] ^ n[o++], A = t[e++] ^ n[o++], m = t[e++] ^ n[o++], x = t[e++] ^ n[o++], N = t[e++] ^ n[o++], D = s, I = c, w = f, O = l, U = h, k = a, P = d, G = y, z = p, nt = u, ot = E, W = g, rt = A, X = m, F = x, Y = N;
  for (let zt = 0; zt < 8; zt += 2)
    U ^= T(D + rt | 0, 7), z ^= T(U + D | 0, 9), rt ^= T(z + U | 0, 13), D ^= T(rt + z | 0, 18), nt ^= T(k + I | 0, 7), X ^= T(nt + k | 0, 9), I ^= T(X + nt | 0, 13), k ^= T(I + X | 0, 18), F ^= T(ot + P | 0, 7), w ^= T(F + ot | 0, 9), P ^= T(w + F | 0, 13), ot ^= T(P + w | 0, 18), O ^= T(Y + W | 0, 7), G ^= T(O + Y | 0, 9), W ^= T(G + O | 0, 13), Y ^= T(W + G | 0, 18), I ^= T(D + O | 0, 7), w ^= T(I + D | 0, 9), O ^= T(w + I | 0, 13), D ^= T(O + w | 0, 18), P ^= T(k + U | 0, 7), G ^= T(P + k | 0, 9), U ^= T(G + P | 0, 13), k ^= T(U + G | 0, 18), W ^= T(ot + nt | 0, 7), z ^= T(W + ot | 0, 9), nt ^= T(z + W | 0, 13), ot ^= T(nt + z | 0, 18), rt ^= T(Y + F | 0, 7), X ^= T(rt + Y | 0, 9), F ^= T(X + rt | 0, 13), Y ^= T(F + X | 0, 18);
  i[r++] = s + D | 0, i[r++] = c + I | 0, i[r++] = f + w | 0, i[r++] = l + O | 0, i[r++] = h + U | 0, i[r++] = a + k | 0, i[r++] = d + P | 0, i[r++] = y + G | 0, i[r++] = p + z | 0, i[r++] = u + nt | 0, i[r++] = E + ot | 0, i[r++] = g + W | 0, i[r++] = A + rt | 0, i[r++] = m + X | 0, i[r++] = x + F | 0, i[r++] = N + Y | 0;
}
function Wt(t, e, n, o, i) {
  let r = o + 0, s = o + 16 * i;
  for (let c = 0; c < 16; c++)
    n[s + c] = t[e + (2 * i - 1) * 16 + c];
  for (let c = 0; c < i; c++, r += 16, e += 16)
    be(n, s, t, e, n, r), c > 0 && (s += 16), be(n, r, t, e += 16, n, s);
}
function Pn(t, e, n) {
  const o = Me({
    dkLen: 32,
    asyncTick: 10,
    maxmem: 1073742848
  }, n), { N: i, r, p: s, dkLen: c, asyncTick: f, maxmem: l, onProgress: h } = o;
  if (M(i), M(r), M(s), M(c), M(f), M(l), h !== void 0 && typeof h != "function")
    throw new Error("progressCb should be function");
  const a = 128 * r, d = a / 4, y = Math.pow(2, 32);
  if (i <= 1 || (i & i - 1) !== 0 || i > y)
    throw new Error("Scrypt: N must be larger than 1, a power of 2, and less than 2^32");
  if (s < 0 || s > (y - 1) * 32 / a)
    throw new Error("Scrypt: p must be a positive integer less than or equal to ((2^32 - 1) * 32) / (128 * r)");
  if (c < 0 || c > (y - 1) * 32)
    throw new Error("Scrypt: dkLen should be positive integer less than or equal to (2^32 - 1) * 32");
  if (a * (i + s) > l)
    throw new Error("Scrypt: memused is bigger than maxMem. Expected 128 * r * (N + p) > maxmem of " + l);
  const u = Ce(Xe, t, e, { c: 1, dkLen: a * s }), E = pt(u), g = pt(new Uint8Array(a * i)), A = pt(new Uint8Array(a));
  let m = () => {
  };
  if (h) {
    const x = 2 * i * s, N = Math.max(Math.floor(x / 1e4), 1);
    let D = 0;
    m = () => {
      D++, h && (!(D % N) || D === x) && h(D / x);
    };
  }
  return { N: i, r, p: s, dkLen: c, blockSize32: d, V: g, B32: E, B: u, tmp: A, blockMixCb: m, asyncTick: f };
}
function Bn(t, e, n, o, i) {
  const r = Ce(Xe, t, n, { c: 1, dkLen: e });
  return V(n, o, i), r;
}
async function Kn(t, e, n) {
  const { N: o, r: i, p: r, dkLen: s, blockSize32: c, V: f, B32: l, B: h, tmp: a, blockMixCb: d, asyncTick: y } = Pn(t, e, n);
  ut(l);
  for (let p = 0; p < r; p++) {
    const u = c * p;
    for (let g = 0; g < c; g++)
      f[g] = l[u + g];
    let E = 0;
    await Ae(o - 1, y, () => {
      Wt(f, E, f, E += c, i), d();
    }), Wt(f, (o - 1) * c, l, u, i), d(), await Ae(o, y, () => {
      const g = l[u + c - 16] % o;
      for (let A = 0; A < c; A++)
        a[A] = l[u + A] ^ f[g * c + A];
      Wt(a, 0, l, u, i), d();
    });
  }
  return ut(l), Bn(t, s, h, f, a);
}
const vn = /* @__PURE__ */ Uint8Array.from([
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
]), v = /* @__PURE__ */ Uint32Array.from([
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
]), b = /* @__PURE__ */ new Uint32Array(32);
function lt(t, e, n, o, i, r) {
  const s = i[r], c = i[r + 1];
  let f = b[2 * t], l = b[2 * t + 1], h = b[2 * e], a = b[2 * e + 1], d = b[2 * n], y = b[2 * n + 1], p = b[2 * o], u = b[2 * o + 1], E = oe(f, h, s);
  l = re(E, l, a, c), f = E | 0, { Dh: u, Dl: p } = { Dh: u ^ l, Dl: p ^ f }, { Dh: u, Dl: p } = { Dh: Ge(u, p), Dl: ze(u) }, { h: y, l: d } = We(y, d, u, p), { Bh: a, Bl: h } = { Bh: a ^ y, Bl: h ^ d }, { Bh: a, Bl: h } = { Bh: Rt(a, h, 24), Bl: Ht(a, h, 24) }, b[2 * t] = f, b[2 * t + 1] = l, b[2 * e] = h, b[2 * e + 1] = a, b[2 * n] = d, b[2 * n + 1] = y, b[2 * o] = p, b[2 * o + 1] = u;
}
function at(t, e, n, o, i, r) {
  const s = i[r], c = i[r + 1];
  let f = b[2 * t], l = b[2 * t + 1], h = b[2 * e], a = b[2 * e + 1], d = b[2 * n], y = b[2 * n + 1], p = b[2 * o], u = b[2 * o + 1], E = oe(f, h, s);
  l = re(E, l, a, c), f = E | 0, { Dh: u, Dl: p } = { Dh: u ^ l, Dl: p ^ f }, { Dh: u, Dl: p } = { Dh: Rt(u, p, 16), Dl: Ht(u, p, 16) }, { h: y, l: d } = We(y, d, u, p), { Bh: a, Bl: h } = { Bh: a ^ y, Bl: h ^ d }, { Bh: a, Bl: h } = { Bh: $e(a, h, 63), Bl: je(a, h, 63) }, b[2 * t] = f, b[2 * t + 1] = l, b[2 * e] = h, b[2 * e + 1] = a, b[2 * n] = d, b[2 * n + 1] = y, b[2 * o] = p, b[2 * o + 1] = u;
}
function Rn(t, e = {}, n, o, i) {
  if (M(n), t < 0 || t > n)
    throw new Error("outputLen bigger than keyLen");
  const { key: r, salt: s, personalization: c } = e;
  if (r !== void 0 && (r.length < 1 || r.length > n))
    throw new Error("key length must be undefined or 1.." + n);
  if (s !== void 0 && s.length !== o)
    throw new Error("salt must be undefined or " + o);
  if (c !== void 0 && c.length !== i)
    throw new Error("personalization must be undefined or " + i);
}
class Hn extends ne {
  constructor(e, n) {
    super(), this.finished = !1, this.destroyed = !1, this.length = 0, this.pos = 0, M(e), M(n), this.blockLen = e, this.outputLen = n, this.buffer = new Uint8Array(e), this.buffer32 = pt(this.buffer);
  }
  update(e) {
    xt(this), e = Et(e), gt(e);
    const { blockLen: n, buffer: o, buffer32: i } = this, r = e.length, s = e.byteOffset, c = e.buffer;
    for (let f = 0; f < r; ) {
      this.pos === n && (ut(i), this.compress(i, 0, !1), ut(i), this.pos = 0);
      const l = Math.min(n - this.pos, r - f), h = s + f;
      if (l === n && !(h % 4) && f + l < r) {
        const a = new Uint32Array(c, h, Math.floor((r - f) / 4));
        ut(a);
        for (let d = 0; f + n < r; d += i.length, f += n)
          this.length += n, this.compress(a, d, !1);
        ut(a);
        continue;
      }
      o.set(e.subarray(f, f + l), this.pos), this.pos += l, this.length += l, f += l;
    }
    return this;
  }
  digestInto(e) {
    xt(this), Be(e, this);
    const { pos: n, buffer32: o } = this;
    this.finished = !0, V(this.buffer.subarray(n)), ut(o), this.compress(o, 0, !0), ut(o);
    const i = pt(e);
    this.get().forEach((r, s) => i[s] = it(r));
  }
  digest() {
    const { buffer: e, outputLen: n } = this;
    this.digestInto(e);
    const o = e.slice(0, n);
    return this.destroy(), o;
  }
  _cloneInto(e) {
    const { buffer: n, length: o, finished: i, destroyed: r, outputLen: s, pos: c } = this;
    return e || (e = new this.constructor({ dkLen: s })), e.set(...this.get()), e.buffer.set(n), e.destroyed = r, e.finished = i, e.length = o, e.pos = c, e.outputLen = s, e;
  }
  clone() {
    return this._cloneInto();
  }
}
class Mn extends Hn {
  constructor(e = {}) {
    const n = e.dkLen === void 0 ? 64 : e.dkLen;
    super(128, n), this.v0l = v[0] | 0, this.v0h = v[1] | 0, this.v1l = v[2] | 0, this.v1h = v[3] | 0, this.v2l = v[4] | 0, this.v2h = v[5] | 0, this.v3l = v[6] | 0, this.v3h = v[7] | 0, this.v4l = v[8] | 0, this.v4h = v[9] | 0, this.v5l = v[10] | 0, this.v5h = v[11] | 0, this.v6l = v[12] | 0, this.v6h = v[13] | 0, this.v7l = v[14] | 0, this.v7h = v[15] | 0, Rn(n, e, 64, 16, 16);
    let { key: o, personalization: i, salt: r } = e, s = 0;
    if (o !== void 0 && (o = Et(o), s = o.length), this.v0l ^= this.outputLen | s << 8 | 65536 | 1 << 24, r !== void 0) {
      r = Et(r);
      const c = pt(r);
      this.v4l ^= it(c[0]), this.v4h ^= it(c[1]), this.v5l ^= it(c[2]), this.v5h ^= it(c[3]);
    }
    if (i !== void 0) {
      i = Et(i);
      const c = pt(i);
      this.v6l ^= it(c[0]), this.v6h ^= it(c[1]), this.v7l ^= it(c[2]), this.v7h ^= it(c[3]);
    }
    if (o !== void 0) {
      const c = new Uint8Array(this.blockLen);
      c.set(o), this.update(c);
    }
  }
  // prettier-ignore
  get() {
    let { v0l: e, v0h: n, v1l: o, v1h: i, v2l: r, v2h: s, v3l: c, v3h: f, v4l: l, v4h: h, v5l: a, v5h: d, v6l: y, v6h: p, v7l: u, v7h: E } = this;
    return [e, n, o, i, r, s, c, f, l, h, a, d, y, p, u, E];
  }
  // prettier-ignore
  set(e, n, o, i, r, s, c, f, l, h, a, d, y, p, u, E) {
    this.v0l = e | 0, this.v0h = n | 0, this.v1l = o | 0, this.v1h = i | 0, this.v2l = r | 0, this.v2h = s | 0, this.v3l = c | 0, this.v3h = f | 0, this.v4l = l | 0, this.v4h = h | 0, this.v5l = a | 0, this.v5h = d | 0, this.v6l = y | 0, this.v6h = p | 0, this.v7l = u | 0, this.v7h = E | 0;
  }
  compress(e, n, o) {
    this.get().forEach((f, l) => b[l] = f), b.set(v, 16);
    let { h: i, l: r } = kn(BigInt(this.length));
    b[24] = v[8] ^ r, b[25] = v[9] ^ i, o && (b[28] = ~b[28], b[29] = ~b[29]);
    let s = 0;
    const c = vn;
    for (let f = 0; f < 12; f++)
      lt(0, 4, 8, 12, e, n + 2 * c[s++]), at(0, 4, 8, 12, e, n + 2 * c[s++]), lt(1, 5, 9, 13, e, n + 2 * c[s++]), at(1, 5, 9, 13, e, n + 2 * c[s++]), lt(2, 6, 10, 14, e, n + 2 * c[s++]), at(2, 6, 10, 14, e, n + 2 * c[s++]), lt(3, 7, 11, 15, e, n + 2 * c[s++]), at(3, 7, 11, 15, e, n + 2 * c[s++]), lt(0, 5, 10, 15, e, n + 2 * c[s++]), at(0, 5, 10, 15, e, n + 2 * c[s++]), lt(1, 6, 11, 12, e, n + 2 * c[s++]), at(1, 6, 11, 12, e, n + 2 * c[s++]), lt(2, 7, 8, 13, e, n + 2 * c[s++]), at(2, 7, 8, 13, e, n + 2 * c[s++]), lt(3, 4, 9, 14, e, n + 2 * c[s++]), at(3, 4, 9, 14, e, n + 2 * c[s++]);
    this.v0l ^= b[0] ^ b[16], this.v0h ^= b[1] ^ b[17], this.v1l ^= b[2] ^ b[18], this.v1h ^= b[3] ^ b[19], this.v2l ^= b[4] ^ b[20], this.v2h ^= b[5] ^ b[21], this.v3l ^= b[6] ^ b[22], this.v3h ^= b[7] ^ b[23], this.v4l ^= b[8] ^ b[24], this.v4h ^= b[9] ^ b[25], this.v5l ^= b[10] ^ b[26], this.v5h ^= b[11] ^ b[27], this.v6l ^= b[12] ^ b[28], this.v6h ^= b[13] ^ b[29], this.v7l ^= b[14] ^ b[30], this.v7h ^= b[15] ^ b[31], V(b);
  }
  destroy() {
    this.destroyed = !0, V(this.buffer32), this.set(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
  }
}
const Lt = /* @__PURE__ */ wn((t) => new Mn(t)), Ye = { Argond2d: 0, Argon2i: 1, Argon2id: 2 }, Dt = 4, me = (t) => t === void 0 ? Uint8Array.of() : Ut(t);
function Zt(t, e) {
  const n = t & 65535, o = t >>> 16, i = e & 65535, r = e >>> 16, s = Math.imul(n, i), c = Math.imul(o, i), f = Math.imul(n, r), l = Math.imul(o, r), h = (s >>> 16) + (c & 65535) + f, a = l + (c >>> 16) + (h >>> 16) | 0, d = h << 16 | s & 65535;
  return { h: a, l: d };
}
function Vn(t, e) {
  const { h: n, l: o } = Zt(t, e);
  return { h: (n << 1 | o >>> 31) & 4294967295, l: o << 1 & 4294967295 };
}
function St(t, e, n, o) {
  const { h: i, l: r } = Vn(e, o), s = oe(e, o, r);
  return { h: re(s, t, n, i), l: s | 0 };
}
const K = new Uint32Array(256);
function ht(t, e, n, o) {
  let i = K[2 * t], r = K[2 * t + 1], s = K[2 * e], c = K[2 * e + 1], f = K[2 * n], l = K[2 * n + 1], h = K[2 * o], a = K[2 * o + 1];
  ({ h: r, l: i } = St(r, i, c, s)), { Dh: a, Dl: h } = { Dh: a ^ r, Dl: h ^ i }, { Dh: a, Dl: h } = { Dh: Ge(a, h), Dl: ze(a) }, { h: l, l: f } = St(l, f, a, h), { Bh: c, Bl: s } = { Bh: c ^ l, Bl: s ^ f }, { Bh: c, Bl: s } = { Bh: Rt(c, s, 24), Bl: Ht(c, s, 24) }, { h: r, l: i } = St(r, i, c, s), { Dh: a, Dl: h } = { Dh: a ^ r, Dl: h ^ i }, { Dh: a, Dl: h } = { Dh: Rt(a, h, 16), Dl: Ht(a, h, 16) }, { h: l, l: f } = St(l, f, a, h), { Bh: c, Bl: s } = { Bh: c ^ l, Bl: s ^ f }, { Bh: c, Bl: s } = { Bh: $e(c, s, 63), Bl: je(c, s, 63) }, K[2 * t] = i, K[2 * t + 1] = r, K[2 * e] = s, K[2 * e + 1] = c, K[2 * n] = f, K[2 * n + 1] = l, K[2 * o] = h, K[2 * o + 1] = a;
}
function xe(t, e, n, o, i, r, s, c, f, l, h, a, d, y, p, u) {
  ht(t, i, f, d), ht(e, r, l, y), ht(n, s, h, p), ht(o, c, a, u), ht(t, r, h, u), ht(e, s, a, d), ht(n, c, f, y), ht(o, i, l, p);
}
function Nt(t, e, n, o, i) {
  for (let r = 0; r < 256; r++)
    K[r] = t[e + r] ^ t[n + r];
  for (let r = 0; r < 128; r += 16)
    xe(r, r + 1, r + 2, r + 3, r + 4, r + 5, r + 6, r + 7, r + 8, r + 9, r + 10, r + 11, r + 12, r + 13, r + 14, r + 15);
  for (let r = 0; r < 16; r += 2)
    xe(r, r + 1, r + 16, r + 17, r + 32, r + 33, r + 48, r + 49, r + 64, r + 65, r + 80, r + 81, r + 96, r + 97, r + 112, r + 113);
  if (i)
    for (let r = 0; r < 256; r++)
      t[o + r] ^= K[r] ^ t[e + r] ^ t[n + r];
  else
    for (let r = 0; r < 256; r++)
      t[o + r] = K[r] ^ t[e + r] ^ t[n + r];
  V(K);
}
function qt(t, e) {
  const n = Ot(t), o = new Uint32Array(1), i = Ot(o);
  if (o[0] = e, e <= 64)
    return Lt.create({ dkLen: e }).update(i).update(n).digest();
  const r = new Uint8Array(e);
  let s = Lt.create({}).update(i).update(n).digest(), c = 0;
  for (r.set(s.subarray(0, 32)), c += 32; e - c > 64; c += 32) {
    const f = Lt.create({}).update(s);
    f.digestInto(s), f.destroy(), r.set(s.subarray(0, 32), c);
  }
  return r.set(Lt(s, { dkLen: e - c }), c), V(s, o), pt(r);
}
function Fn(t, e, n, o, i, r, s = !1) {
  let c;
  t === 0 ? e === 0 ? c = i - 1 : s ? c = e * o + i - 1 : c = e * o + (i == 0 ? -1 : 0) : s ? c = n - o + i - 1 : c = n - o + (i == 0 ? -1 : 0);
  const f = t !== 0 && e !== Dt - 1 ? (e + 1) * o : 0, l = c - 1 - Zt(c, Zt(r, r).h).h;
  return (f + l) % n;
}
const Ze = Math.pow(2, 32);
function dt(t) {
  return Number.isSafeInteger(t) && t >= 0 && t < Ze;
}
function Cn(t) {
  const e = {
    version: 19,
    dkLen: 32,
    maxmem: Ze - 1,
    asyncTick: 10
  };
  for (let [f, l] of Object.entries(t))
    l != null && (e[f] = l);
  const { dkLen: n, p: o, m: i, t: r, version: s, onProgress: c } = e;
  if (!dt(n) || n < 4)
    throw new Error("dkLen should be at least 4 bytes");
  if (!dt(o) || o < 1 || o >= Math.pow(2, 24))
    throw new Error("p should be 1 <= p < 2^24");
  if (!dt(i))
    throw new Error("m should be 0 <= m < 2^32");
  if (!dt(r) || r < 1)
    throw new Error("t (iterations) should be 1 <= t < 2^32");
  if (c !== void 0 && typeof c != "function")
    throw new Error("progressCb should be function");
  if (!dt(i) || i < 8 * o)
    throw new Error("memory should be at least 8*p bytes");
  if (s !== 16 && s !== 19)
    throw new Error("unknown version=" + s);
  return e;
}
function $n(t, e, n, o) {
  if (t = Ut(t), e = Ut(e), gt(t), gt(e), !dt(t.length))
    throw new Error("password should be less than 4 GB");
  if (!dt(e.length) || e.length < 8)
    throw new Error("salt should be at least 8 bytes and less than 4 GB");
  if (!Object.values(Ye).includes(n))
    throw new Error("invalid type");
  let { p: i, dkLen: r, m: s, t: c, version: f, key: l, personalization: h, maxmem: a, onProgress: d, asyncTick: y } = Cn(o);
  l = me(l), h = me(h);
  const p = Lt.create({}), u = new Uint32Array(1), E = Ot(u);
  for (let U of [i, r, s, c, f, n])
    u[0] = U, p.update(E);
  for (let U of [t, e, l, h])
    u[0] = U.length, p.update(E).update(U);
  const g = new Uint32Array(18), A = Ot(g);
  p.digestInto(A);
  const m = i, x = 4 * i * Math.floor(s / (Dt * i)), N = Math.floor(x / i), D = Math.floor(N / Dt), I = x * 256;
  if (!dt(a) || I > a)
    throw new Error("mem should be less than 2**32, got: maxmem=" + a + ", memused=" + I);
  const w = new Uint32Array(I);
  for (let U = 0; U < i; U++) {
    const k = 256 * N * U;
    g[17] = U, g[16] = 0, w.set(qt(g, 1024), k), g[16] = 1, w.set(qt(g, 1024), k + 256);
  }
  let O = () => {
  };
  if (d) {
    const U = c * Dt * i * D, k = Math.max(Math.floor(U / 1e4), 1);
    let P = 0;
    O = () => {
      P++, d && (!(P % k) || P === U) && d(P / U);
    };
  }
  return V(u, g), { type: n, mP: x, p: i, t: c, version: f, B: w, laneLen: N, lanes: m, segmentLen: D, dkLen: r, perBlock: O, asyncTick: y };
}
function jn(t, e, n, o) {
  const i = new Uint32Array(256);
  for (let s = 0; s < e; s++)
    for (let c = 0; c < 256; c++)
      i[c] ^= t[256 * (n * s + n - 1) + c];
  const r = Ot(qt(i, o));
  return V(i), r;
}
function Gn(t, e, n, o, i, r, s, c, f, l, h, a, d) {
  l % s && (h = l - 1);
  let y, p;
  if (a) {
    let A = r % 128;
    A === 0 && (e[268]++, Nt(e, 256, 2 * 256, 0, !1), Nt(e, 0, 2 * 256, 0, !1)), y = e[2 * A], p = e[2 * A + 1];
  } else {
    const A = 256 * h;
    y = t[A], p = t[A + 1];
  }
  const u = o === 0 && i === 0 ? n : p % f, E = Fn(o, i, s, c, r, y, u == n), g = s * u + E;
  Nt(t, 256 * h, 256 * g, l * 256, d);
}
async function zn(t, e, n, o) {
  const { mP: i, p: r, t: s, version: c, B: f, laneLen: l, lanes: h, segmentLen: a, dkLen: d, perBlock: y, asyncTick: p } = $n(e, n, t, o), u = new Uint32Array(3 * 256);
  u[262] = i, u[264] = s, u[266] = t;
  let E = Date.now();
  for (let g = 0; g < s; g++) {
    const A = g !== 0 && c === 19;
    u[256] = g;
    for (let m = 0; m < Dt; m++) {
      u[260] = m;
      const x = g === 0 && m < 2;
      for (let N = 0; N < r; N++) {
        u[258] = N, u[268] = 0;
        let D = 0;
        g === 0 && m === 0 && (D = 2, x && (u[268]++, Nt(u, 256, 2 * 256, 0, !1), Nt(u, 0, 2 * 256, 0, !1)));
        let I = N * l + m * a + D, w = I % l ? I - 1 : I + l - 1;
        for (let O = D; O < a; O++, I++, w++) {
          y(), Gn(f, u, N, g, m, O, l, a, h, I, w, x, A);
          const U = Date.now() - E;
          U >= 0 && U < p || (await Re(), E += U);
        }
      }
    }
  }
  return V(u), jn(f, r, l, d);
}
const Wn = (t, e, n) => zn(Ye.Argon2id, t, e, n);
/*! noble-ciphers - MIT License (c) 2023 Paul Miller (paulmillr.com) */
function qe(t) {
  return t instanceof Uint8Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint8Array";
}
function R(t, ...e) {
  if (!qe(t))
    throw new Error("Uint8Array expected");
  if (e.length > 0 && !e.includes(t.length))
    throw new Error("Uint8Array expected of length " + e + ", got length=" + t.length);
}
function Mt(t, e = !0) {
  if (t.destroyed)
    throw new Error("Hash instance has been destroyed");
  if (e && t.finished)
    throw new Error("Hash#digest() has already been called");
}
function Je(t, e) {
  R(t);
  const n = e.outputLen;
  if (t.length < n)
    throw new Error("digestInto() expects output buffer of length at least " + n);
}
function Xn(t) {
  return new Uint8Array(t.buffer, t.byteOffset, t.byteLength);
}
function C(t) {
  return new Uint32Array(t.buffer, t.byteOffset, Math.floor(t.byteLength / 4));
}
function et(...t) {
  for (let e = 0; e < t.length; e++)
    t[e].fill(0);
}
function Gt(t) {
  return new DataView(t.buffer, t.byteOffset, t.byteLength);
}
const Yn = new Uint8Array(new Uint32Array([287454020]).buffer)[0] === 68;
function Zn(t) {
  if (typeof t != "string")
    throw new Error("string expected");
  return new Uint8Array(new TextEncoder().encode(t));
}
function kt(t) {
  if (typeof t == "string")
    t = Zn(t);
  else if (qe(t))
    t = wt(t);
  else
    throw new Error("Uint8Array expected, got " + typeof t);
  return t;
}
function qn(...t) {
  let e = 0;
  for (let o = 0; o < t.length; o++) {
    const i = t[o];
    R(i), e += i.length;
  }
  const n = new Uint8Array(e);
  for (let o = 0, i = 0; o < t.length; o++) {
    const r = t[o];
    n.set(r, i), i += r.length;
  }
  return n;
}
function Qe(t, e) {
  if (t.length !== e.length)
    return !1;
  let n = 0;
  for (let o = 0; o < t.length; o++)
    n |= t[o] ^ e[o];
  return n === 0;
}
const tn = /* @__NO_SIDE_EFFECTS__ */ (t, e) => {
  function n(o, ...i) {
    if (R(o), !Yn)
      throw new Error("Non little-endian hardware is not yet supported");
    if (t.nonceLength !== void 0) {
      const h = i[0];
      if (!h)
        throw new Error("nonce / iv required");
      t.varSizeNonce ? R(h) : R(h, t.nonceLength);
    }
    const r = t.tagLength;
    r && i[1] !== void 0 && R(i[1]);
    const s = e(o, ...i), c = (h, a) => {
      if (a !== void 0) {
        if (h !== 2)
          throw new Error("cipher output not supported");
        R(a);
      }
    };
    let f = !1;
    return {
      encrypt(h, a) {
        if (f)
          throw new Error("cannot encrypt() twice with same key + nonce");
        return f = !0, R(h), c(s.encrypt.length, a), s.encrypt(h, a);
      },
      decrypt(h, a) {
        if (R(h), r && h.length < r)
          throw new Error("invalid ciphertext length: smaller than tagLength=" + r);
        return c(s.decrypt.length, a), s.decrypt(h, a);
      }
    };
  }
  return Object.assign(n, t), n;
};
function Jn(t, e, n = !0) {
  if (e === void 0)
    return new Uint8Array(t);
  if (e.length !== t)
    throw new Error("invalid output length, expected " + t + ", got: " + e.length);
  if (n && !Vt(e))
    throw new Error("invalid output, must be aligned");
  return e;
}
function Jt(t, e, n, o) {
  if (typeof t.setBigUint64 == "function")
    return t.setBigUint64(e, n, o);
  const i = BigInt(32), r = BigInt(4294967295), s = Number(n >> i & r), c = Number(n & r), f = 0, l = 4;
  t.setUint32(e + f, s, o), t.setUint32(e + l, c, o);
}
function Qn(t, e, n) {
  const o = new Uint8Array(16), i = Gt(o);
  return Jt(i, 0, BigInt(e), n), Jt(i, 8, BigInt(t), n), o;
}
function Vt(t) {
  return t.byteOffset % 4 === 0;
}
function wt(t) {
  return Uint8Array.from(t);
}
const st = 16, ie = /* @__PURE__ */ new Uint8Array(16), J = C(ie), to = 225, eo = (t, e, n, o) => {
  const i = o & 1;
  return {
    s3: n << 31 | o >>> 1,
    s2: e << 31 | n >>> 1,
    s1: t << 31 | e >>> 1,
    s0: t >>> 1 ^ to << 24 & -(i & 1)
    // reduce % poly
  };
}, j = (t) => (t >>> 0 & 255) << 24 | (t >>> 8 & 255) << 16 | (t >>> 16 & 255) << 8 | t >>> 24 & 255 | 0;
function no(t) {
  t.reverse();
  const e = t[15] & 1;
  let n = 0;
  for (let o = 0; o < t.length; o++) {
    const i = t[o];
    t[o] = i >>> 1 | n, n = (i & 1) << 7;
  }
  return t[0] ^= -e & 225, t;
}
const oo = (t) => t > 64 * 1024 ? 8 : t > 1024 ? 4 : 2;
class en {
  // We select bits per window adaptively based on expectedLength
  constructor(e, n) {
    this.blockLen = st, this.outputLen = st, this.s0 = 0, this.s1 = 0, this.s2 = 0, this.s3 = 0, this.finished = !1, e = kt(e), R(e, 16);
    const o = Gt(e);
    let i = o.getUint32(0, !1), r = o.getUint32(4, !1), s = o.getUint32(8, !1), c = o.getUint32(12, !1);
    const f = [];
    for (let p = 0; p < 128; p++)
      f.push({ s0: j(i), s1: j(r), s2: j(s), s3: j(c) }), { s0: i, s1: r, s2: s, s3: c } = eo(i, r, s, c);
    const l = oo(n || 1024);
    if (![1, 2, 4, 8].includes(l))
      throw new Error("ghash: invalid window size, expected 2, 4 or 8");
    this.W = l;
    const a = 128 / l, d = this.windowSize = 2 ** l, y = [];
    for (let p = 0; p < a; p++)
      for (let u = 0; u < d; u++) {
        let E = 0, g = 0, A = 0, m = 0;
        for (let x = 0; x < l; x++) {
          if (!(u >>> l - x - 1 & 1))
            continue;
          const { s0: D, s1: I, s2: w, s3: O } = f[l * p + x];
          E ^= D, g ^= I, A ^= w, m ^= O;
        }
        y.push({ s0: E, s1: g, s2: A, s3: m });
      }
    this.t = y;
  }
  _updateBlock(e, n, o, i) {
    e ^= this.s0, n ^= this.s1, o ^= this.s2, i ^= this.s3;
    const { W: r, t: s, windowSize: c } = this;
    let f = 0, l = 0, h = 0, a = 0;
    const d = (1 << r) - 1;
    let y = 0;
    for (const p of [e, n, o, i])
      for (let u = 0; u < 4; u++) {
        const E = p >>> 8 * u & 255;
        for (let g = 8 / r - 1; g >= 0; g--) {
          const A = E >>> r * g & d, { s0: m, s1: x, s2: N, s3: D } = s[y * c + A];
          f ^= m, l ^= x, h ^= N, a ^= D, y += 1;
        }
      }
    this.s0 = f, this.s1 = l, this.s2 = h, this.s3 = a;
  }
  update(e) {
    Mt(this), e = kt(e), R(e);
    const n = C(e), o = Math.floor(e.length / st), i = e.length % st;
    for (let r = 0; r < o; r++)
      this._updateBlock(n[r * 4 + 0], n[r * 4 + 1], n[r * 4 + 2], n[r * 4 + 3]);
    return i && (ie.set(e.subarray(o * st)), this._updateBlock(J[0], J[1], J[2], J[3]), et(J)), this;
  }
  destroy() {
    const { t: e } = this;
    for (const n of e)
      n.s0 = 0, n.s1 = 0, n.s2 = 0, n.s3 = 0;
  }
  digestInto(e) {
    Mt(this), Je(e, this), this.finished = !0;
    const { s0: n, s1: o, s2: i, s3: r } = this, s = C(e);
    return s[0] = n, s[1] = o, s[2] = i, s[3] = r, e;
  }
  digest() {
    const e = new Uint8Array(st);
    return this.digestInto(e), this.destroy(), e;
  }
}
class ro extends en {
  constructor(e, n) {
    e = kt(e), R(e);
    const o = no(wt(e));
    super(o, n), et(o);
  }
  update(e) {
    e = kt(e), Mt(this);
    const n = C(e), o = e.length % st, i = Math.floor(e.length / st);
    for (let r = 0; r < i; r++)
      this._updateBlock(j(n[r * 4 + 3]), j(n[r * 4 + 2]), j(n[r * 4 + 1]), j(n[r * 4 + 0]));
    return o && (ie.set(e.subarray(i * st)), this._updateBlock(j(J[3]), j(J[2]), j(J[1]), j(J[0])), et(J)), this;
  }
  digestInto(e) {
    Mt(this), Je(e, this), this.finished = !0;
    const { s0: n, s1: o, s2: i, s3: r } = this, s = C(e);
    return s[0] = n, s[1] = o, s[2] = i, s[3] = r, e.reverse();
  }
}
function nn(t) {
  const e = (o, i) => t(i, o.length).update(kt(o)).digest(), n = t(new Uint8Array(16), 0);
  return e.outputLen = n.outputLen, e.blockLen = n.blockLen, e.create = (o, i) => t(o, i), e;
}
const we = nn((t, e) => new en(t, e));
nn((t, e) => new ro(t, e));
const Qt = 16, io = 4, Pt = /* @__PURE__ */ new Uint8Array(Qt), so = 283;
function se(t) {
  return t << 1 ^ so & -(t >> 7);
}
function mt(t, e) {
  let n = 0;
  for (; e > 0; e >>= 1)
    n ^= t & -(e & 1), t = se(t);
  return n;
}
const te = /* @__PURE__ */ (() => {
  const t = new Uint8Array(256);
  for (let n = 0, o = 1; n < 256; n++, o ^= se(o))
    t[n] = o;
  const e = new Uint8Array(256);
  e[0] = 99;
  for (let n = 0; n < 255; n++) {
    let o = t[255 - n];
    o |= o << 8, e[t[n]] = (o ^ o >> 4 ^ o >> 5 ^ o >> 6 ^ o >> 7 ^ 99) & 255;
  }
  return et(t), e;
})(), co = /* @__PURE__ */ te.map((t, e) => te.indexOf(e)), fo = (t) => t << 24 | t >>> 8, Xt = (t) => t << 8 | t >>> 24, Le = (t) => t << 24 & 4278190080 | t << 8 & 16711680 | t >>> 8 & 65280 | t >>> 24 & 255;
function on(t, e) {
  if (t.length !== 256)
    throw new Error("Wrong sbox length");
  const n = new Uint32Array(256).map((l, h) => e(t[h])), o = n.map(Xt), i = o.map(Xt), r = i.map(Xt), s = new Uint32Array(256 * 256), c = new Uint32Array(256 * 256), f = new Uint16Array(256 * 256);
  for (let l = 0; l < 256; l++)
    for (let h = 0; h < 256; h++) {
      const a = l * 256 + h;
      s[a] = n[l] ^ o[h], c[a] = i[l] ^ r[h], f[a] = t[l] << 8 | t[h];
    }
  return { sbox: t, sbox2: f, T0: n, T1: o, T2: i, T3: r, T01: s, T23: c };
}
const ce = /* @__PURE__ */ on(te, (t) => mt(t, 3) << 24 | t << 16 | t << 8 | mt(t, 2)), rn = /* @__PURE__ */ on(co, (t) => mt(t, 11) << 24 | mt(t, 13) << 16 | mt(t, 9) << 8 | mt(t, 14)), lo = /* @__PURE__ */ (() => {
  const t = new Uint8Array(16);
  for (let e = 0, n = 1; e < 16; e++, n = se(n))
    t[e] = n;
  return t;
})();
function fe(t) {
  R(t);
  const e = t.length;
  if (![16, 24, 32].includes(e))
    throw new Error("aes: invalid key size, should be 16, 24 or 32, got " + e);
  const { sbox2: n } = ce, o = [];
  Vt(t) || o.push(t = wt(t));
  const i = C(t), r = i.length, s = (f) => Q(n, f, f, f, f), c = new Uint32Array(e + 28);
  c.set(i);
  for (let f = r; f < c.length; f++) {
    let l = c[f - 1];
    f % r === 0 ? l = s(fo(l)) ^ lo[f / r - 1] : r > 6 && f % r === 4 && (l = s(l)), c[f] = c[f - r] ^ l;
  }
  return et(...o), c;
}
function ao(t) {
  const e = fe(t), n = e.slice(), o = e.length, { sbox2: i } = ce, { T0: r, T1: s, T2: c, T3: f } = rn;
  for (let l = 0; l < o; l += 4)
    for (let h = 0; h < 4; h++)
      n[l + h] = e[o - l - 4 + h];
  et(e);
  for (let l = 4; l < o - 4; l++) {
    const h = n[l], a = Q(i, h, h, h, h);
    n[l] = r[a & 255] ^ s[a >>> 8 & 255] ^ c[a >>> 16 & 255] ^ f[a >>> 24];
  }
  return n;
}
function yt(t, e, n, o, i, r) {
  return t[n << 8 & 65280 | o >>> 8 & 255] ^ e[i >>> 8 & 65280 | r >>> 24 & 255];
}
function Q(t, e, n, o, i) {
  return t[e & 255 | n & 65280] | t[o >>> 16 & 255 | i >>> 16 & 65280] << 16;
}
function Ft(t, e, n, o, i) {
  const { sbox2: r, T01: s, T23: c } = ce;
  let f = 0;
  e ^= t[f++], n ^= t[f++], o ^= t[f++], i ^= t[f++];
  const l = t.length / 4 - 2;
  for (let p = 0; p < l; p++) {
    const u = t[f++] ^ yt(s, c, e, n, o, i), E = t[f++] ^ yt(s, c, n, o, i, e), g = t[f++] ^ yt(s, c, o, i, e, n), A = t[f++] ^ yt(s, c, i, e, n, o);
    e = u, n = E, o = g, i = A;
  }
  const h = t[f++] ^ Q(r, e, n, o, i), a = t[f++] ^ Q(r, n, o, i, e), d = t[f++] ^ Q(r, o, i, e, n), y = t[f++] ^ Q(r, i, e, n, o);
  return { s0: h, s1: a, s2: d, s3: y };
}
function sn(t, e, n, o, i) {
  const { sbox2: r, T01: s, T23: c } = rn;
  let f = 0;
  e ^= t[f++], n ^= t[f++], o ^= t[f++], i ^= t[f++];
  const l = t.length / 4 - 2;
  for (let p = 0; p < l; p++) {
    const u = t[f++] ^ yt(s, c, e, i, o, n), E = t[f++] ^ yt(s, c, n, e, i, o), g = t[f++] ^ yt(s, c, o, n, e, i), A = t[f++] ^ yt(s, c, i, o, n, e);
    e = u, n = E, o = g, i = A;
  }
  const h = t[f++] ^ Q(r, e, i, o, n), a = t[f++] ^ Q(r, n, e, i, o), d = t[f++] ^ Q(r, o, n, e, i), y = t[f++] ^ Q(r, i, o, n, e);
  return { s0: h, s1: a, s2: d, s3: y };
}
function Bt(t, e, n, o, i) {
  R(n, Qt), R(o), i = Jn(o.length, i);
  const r = n, s = C(r), c = Gt(r), f = C(o), l = C(i), h = e ? 0 : 12, a = o.length;
  let d = c.getUint32(h, e), { s0: y, s1: p, s2: u, s3: E } = Ft(t, s[0], s[1], s[2], s[3]);
  for (let A = 0; A + 4 <= f.length; A += 4)
    l[A + 0] = f[A + 0] ^ y, l[A + 1] = f[A + 1] ^ p, l[A + 2] = f[A + 2] ^ u, l[A + 3] = f[A + 3] ^ E, d = d + 1 >>> 0, c.setUint32(h, d, e), { s0: y, s1: p, s2: u, s3: E } = Ft(t, s[0], s[1], s[2], s[3]);
  const g = Qt * Math.floor(f.length / io);
  if (g < a) {
    const A = new Uint32Array([y, p, u, E]), m = Xn(A);
    for (let x = g, N = 0; x < a; x++, N++)
      i[x] = o[x] ^ m[N];
    et(A);
  }
  return i;
}
function ho(t, e, n, o, i) {
  const r = i ? i.length : 0, s = t.create(n, o.length + r);
  i && s.update(i);
  const c = Qn(8 * o.length, 8 * r, e);
  s.update(o), s.update(c);
  const f = s.digest();
  return et(c), f;
}
const cn = /* @__PURE__ */ tn({ blockSize: 16, nonceLength: 12, tagLength: 16, varSizeNonce: !0 }, function(e, n, o) {
  if (n.length < 8)
    throw new Error("aes/gcm: invalid nonce length");
  const i = 16;
  function r(c, f, l) {
    const h = ho(we, !1, c, l, o);
    for (let a = 0; a < f.length; a++)
      h[a] ^= f[a];
    return h;
  }
  function s() {
    const c = fe(e), f = Pt.slice(), l = Pt.slice();
    if (Bt(c, !1, l, l, f), n.length === 12)
      l.set(n);
    else {
      const a = Pt.slice(), d = Gt(a);
      Jt(d, 8, BigInt(n.length * 8), !1);
      const y = we.create(f).update(n).update(a);
      y.digestInto(l), y.destroy();
    }
    const h = Bt(c, !1, l, Pt);
    return { xk: c, authKey: f, counter: l, tagMask: h };
  }
  return {
    encrypt(c) {
      const { xk: f, authKey: l, counter: h, tagMask: a } = s(), d = new Uint8Array(c.length + i), y = [f, l, h, a];
      Vt(c) || y.push(c = wt(c)), Bt(f, !1, h, c, d.subarray(0, c.length));
      const p = r(l, a, d.subarray(0, d.length - i));
      return y.push(p), d.set(p, c.length), et(...y), d;
    },
    decrypt(c) {
      const { xk: f, authKey: l, counter: h, tagMask: a } = s(), d = [f, l, a, h];
      Vt(c) || d.push(c = wt(c));
      const y = c.subarray(0, -i), p = c.subarray(-i), u = r(l, a, y);
      if (d.push(u), !Qe(u, p))
        throw new Error("aes/gcm: invalid ghash tag");
      const E = Bt(f, !1, h, y);
      return et(...d), E;
    }
  };
});
function fn(t) {
  return t instanceof Uint32Array || ArrayBuffer.isView(t) && t.constructor.name === "Uint32Array";
}
function uo(t, e) {
  if (R(e, 16), !fn(t))
    throw new Error("_encryptBlock accepts result of expandKeyLE");
  const n = C(e);
  let { s0: o, s1: i, s2: r, s3: s } = Ft(t, n[0], n[1], n[2], n[3]);
  return n[0] = o, n[1] = i, n[2] = r, n[3] = s, e;
}
function yo(t, e) {
  if (R(e, 16), !fn(t))
    throw new Error("_decryptBlock accepts result of expandKeyLE");
  const n = C(e);
  let { s0: o, s1: i, s2: r, s3: s } = sn(t, n[0], n[1], n[2], n[3]);
  return n[0] = o, n[1] = i, n[2] = r, n[3] = s, e;
}
const De = {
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
    const n = fe(t);
    if (e.length === 16)
      uo(n, e);
    else {
      const o = C(e);
      let i = o[0], r = o[1];
      for (let s = 0, c = 1; s < 6; s++)
        for (let f = 2; f < o.length; f += 2, c++) {
          const { s0: l, s1: h, s2: a, s3: d } = Ft(n, i, r, o[f], o[f + 1]);
          i = l, r = h ^ Le(c), o[f] = a, o[f + 1] = d;
        }
      o[0] = i, o[1] = r;
    }
    n.fill(0);
  },
  decrypt(t, e) {
    if (e.length - 8 >= 2 ** 32)
      throw new Error("ciphertext should be less than 4gb");
    const n = ao(t), o = e.length / 8 - 1;
    if (o === 1)
      yo(n, e);
    else {
      const i = C(e);
      let r = i[0], s = i[1];
      for (let c = 0, f = o * 6; c < 6; c++)
        for (let l = o * 2; l >= 1; l -= 2, f--) {
          s ^= Le(f);
          const { s0: h, s1: a, s2: d, s3: y } = sn(n, r, s, i[l], i[l + 1]);
          r = h, s = a, i[l] = d, i[l + 1] = y;
        }
      i[0] = r, i[1] = s;
    }
    n.fill(0);
  }
}, Ne = /* @__PURE__ */ new Uint8Array(8).fill(166), ln = /* @__PURE__ */ tn({ blockSize: 8 }, (t) => ({
  encrypt(e) {
    if (!e.length || e.length % 8 !== 0)
      throw new Error("invalid plaintext length");
    if (e.length === 8)
      throw new Error("8-byte keys not allowed in AESKW, use AESKWP instead");
    const n = qn(Ne, e);
    return De.encrypt(t, n), n;
  },
  decrypt(e) {
    if (e.length % 8 !== 0 || e.length < 24)
      throw new Error("invalid ciphertext length");
    const n = wt(e);
    if (De.decrypt(t, n), !Qe(n.subarray(0, 8), Ne))
      throw new Error("integrity check failed");
    return n.subarray(0, 8).fill(0), n.subarray(8);
  }
})), Ct = "kdna.envelope.aead", $t = "0.1.0", po = ["scrypt-sha256", "argon2id"], Eo = [
  "profile",
  "profile_version",
  "alg",
  "key_wrapping",
  "kdf_profile",
  "key_slots",
  "iv",
  "tag",
  "ciphertext"
], go = ["slot", "kdf_profile", "kdf_params", "wrap", "wrapped_key"], Ao = new TextDecoder("utf-8", { fatal: !0 }), le = new TextEncoder();
let B = class extends Error {
  constructor(e, n, o) {
    super(n), this.name = "EnvelopeError", this.code = e, o !== void 0 && (this.field = o);
  }
};
function S(t, e, n) {
  throw new B(t, e, n);
}
function _o(t) {
  let e = "";
  for (let o = 0; o < t.length; o += 32768)
    e += String.fromCharCode.apply(null, t.subarray(o, o + 32768));
  return btoa(e);
}
function tt(t, e, n, o = "KDNA_ENVELOPE_FIELD_LENGTH") {
  let i = null;
  if (typeof t == "string")
    try {
      const r = atob(t);
      i = Uint8Array.from(r, (s) => s.charCodeAt(0));
    } catch {
      i = null;
    }
  return (!i || _o(i) !== t || n !== void 0 && i.length !== n) && S(
    o,
    `${e} must be canonical base64${n === void 0 ? "" : ` of ${n} bytes`}`,
    e
  ), i;
}
function ee(t) {
  po.includes(t) || S("KDNA_KDF_UNSUPPORTED", `Unsupported KDF profile: ${String(t)}`);
}
function an(t) {
  ee(t?.kdf_profile);
  const e = t.kdf_params, n = t.kdf_profile === "scrypt-sha256" ? { N: 32768, r: 8, p: 1 } : { t: 3, m: 65536, p: 4, dkLen: 32 }, o = [...Object.keys(n), "salt"];
  (!e || typeof e != "object" || Array.isArray(e) || Object.keys(e).length !== o.length || Object.keys(e).some((i) => !o.includes(i)) || Object.entries(n).some(([i, r]) => e[i] !== r)) && S("KDNA_KDF_PARAMS_INVALID", `Invalid fixed parameters for ${t.kdf_profile}`), tt(e.salt, "salt", 16, "KDNA_KDF_PARAMS_INVALID");
}
function bo(t) {
  if (Object.keys(t).some((e) => !Eo.includes(e))) return !1;
  for (const e of t.key_slots)
    if (e === null || typeof e != "object" || Array.isArray(e) || Object.keys(e).some((n) => !go.includes(n)) || typeof e.slot != "string" || e.slot.length === 0) return !1;
  return !0;
}
function ae(t, { slotIndex: e = 0 } = {}) {
  t?.profile !== Ct && S(
    "KDNA_ENVELOPE_PROFILE_UNSUPPORTED",
    `Unsupported profile: ${String(t?.profile)}; supported: ${Ct}`
  ), t.profile_version !== $t && S(
    "KDNA_ENVELOPE_VERSION_UNSUPPORTED",
    `Unsupported profile version: ${String(t.profile_version)}; supported: ${$t}`
  ), t.alg !== "AES-256-GCM" && S("KDNA_ENVELOPE_ALG_UNSUPPORTED", "Only AES-256-GCM is supported"), t.key_wrapping !== "AES-256-KW" && S("KDNA_ENVELOPE_WRAP_UNSUPPORTED", "Only AES-256-KW is supported"), (!Array.isArray(t.key_slots) || t.key_slots.length === 0 || !Number.isInteger(e) || e < 0 || e >= t.key_slots.length) && S("KDNA_ENVELOPE_NO_SLOTS", "No key slot exists at the selected index"), ee(t.kdf_profile);
  for (const o of t.key_slots) ee(o?.kdf_profile);
  t.kdf_profile !== t.key_slots[0].kdf_profile && S("KDNA_ENVELOPE_KDF_MISMATCH", "Envelope KDF must match the primary key slot"), tt(t.iv, "iv", 12), tt(t.tag, "tag", 16), tt(t.ciphertext, "ciphertext");
  for (const o of t.key_slots)
    o.wrap !== "AES-256-KW" && S("KDNA_ENVELOPE_WRAP_UNSUPPORTED", "Only AES-256-KW slot wrapping is supported"), tt(o.wrapped_key, "wrapped_key", 40), an(o);
  bo(t) || S("KDNA_ENVELOPE_SHAPE_INVALID", "Envelope does not match the RFC-0018 schema");
  const n = t.key_slots[e];
  return { slot: n, selection: { slotIndex: e, slot: n.slot, kdf_profile: n.kdf_profile } };
}
async function mo(t, e, { capabilities: n = { argon2id: !0 } } = {}) {
  an(e), typeof t != "string" && S("KDNA_KDF_PARAMS_INVALID", "The supplied password must be a UTF-8 string");
  const o = le.encode(t), i = tt(e.kdf_params.salt, "salt", 16, "KDNA_KDF_PARAMS_INVALID");
  if (e.kdf_profile === "scrypt-sha256") {
    const { N: l, r: h, p: a } = e.kdf_params;
    return Kn(o, i, { N: l, r: h, p: a, dkLen: 32, maxmem: 128 * 1024 * 1024 });
  }
  n.argon2id || S("KDNA_KDF_UNSUPPORTED", "argon2id is unsupported in this build");
  const { t: r, m: s, p: c, dkLen: f } = e.kdf_params;
  return Wn(o, i, { t: r, m: s, p: c, dkLen: f });
}
function xo(t) {
  const e = [
    Ct,
    $t,
    t.asset_uid,
    t.asset_id,
    t.asset_version,
    t.entry_path,
    t.access_mode,
    t.entitlement_profile
  ];
  return e.some((n) => typeof n != "string") && S("KDNA_ENVELOPE_SHAPE_INVALID", "AAD context fields must all be strings"), le.encode(e.join(`
`));
}
function wo(t, e) {
  (!(t instanceof Uint8Array) || t.length !== 32) && S("KDNA_ENVELOPE_FIELD_LENGTH", "KEK must be 32 bytes", "kek");
  let n;
  try {
    n = ln(t).decrypt(e);
  } catch {
    S("KDNA_KW_INTEGRITY", "AES-256-KW integrity check failed");
  }
  return t.fill(0), Uint8Array.from(n);
}
async function Lo({
  envelope: t,
  password: e,
  context: n,
  aad: o,
  slotIndex: i = 0,
  capabilities: r = { argon2id: !0 },
  now: s = Date.now
}) {
  t instanceof ArrayBuffer && (t = new Uint8Array(t)), t instanceof Uint8Array && (t = No(t));
  const { slot: c, selection: f } = ae(t, { slotIndex: i }), l = typeof o == "string" ? le.encode(o) : xo(n ?? {}), h = await mo(e, c, { capabilities: r }), a = wo(h, tt(c.wrapped_key, "wrapped_key", 40)), d = tt(t.iv, "iv", 12), y = tt(t.tag, "tag", 16), p = tt(t.ciphertext, "ciphertext"), u = new Uint8Array(p.length + y.length);
  u.set(p, 0), u.set(y, p.length);
  let E;
  try {
    E = Uint8Array.from(cn(a, d, l).decrypt(u));
  } catch {
    S("KDNA_GCM_AUTH_FAILED", "AES-256-GCM authentication failed");
  } finally {
    a.fill(0);
  }
  return {
    plaintext: E,
    observation: {
      kind: "consumer_unlock_observation",
      profile: Ct,
      profile_version: $t,
      selection: f,
      checked_at_ms: s(),
      proof: "observation_not_authority"
    }
  };
}
const Ie = 8 * 1024 * 1024, Oe = 1e5, Do = 16;
function No(t) {
  (!(t instanceof Uint8Array) || t.length === 0 || t.length > Ie) && S("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR envelope must be a non-empty bounded byte string");
  const e = t;
  let n = 0, o = 0;
  function i(c, f) {
    if (c.length !== f.length) return c.length - f.length;
    for (let l = 0; l < c.length; l += 1)
      if (c[l] !== f[l]) return c[l] - f[l];
    return 0;
  }
  function r(c) {
    o += 1, (o > Oe || c > Do || n >= e.length) && S("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR exceeds the frozen envelope domain");
    const f = e[n];
    n += 1;
    const l = f >> 5, h = f & 31;
    (![0, 3, 4, 5].includes(l) || h > 27) && S("KDNA_ENVELOPE_SHAPE_INVALID", "Unsupported CBOR item in the envelope domain");
    let a = h;
    if (h >= 24) {
      const p = 2 ** (h - 24);
      n + p > e.length && S("KDNA_ENVELOPE_SHAPE_INVALID", "Truncated CBOR"), a = 0;
      for (let u = 0; u < p; u += 1) a = a * 256 + e[n + u];
      n += p, (!Number.isSafeInteger(a) || a < (p === 1 ? 24 : 2 ** (8 * (p / 2)))) && S("KDNA_ENVELOPE_SHAPE_INVALID", "Non-minimal CBOR head");
    }
    if (l === 0) return a;
    if (l === 3) {
      (a > Ie || n + a > e.length) && S("KDNA_ENVELOPE_SHAPE_INVALID", "Truncated CBOR text");
      let p;
      try {
        p = Ao.decode(e.subarray(n, n + a));
      } catch {
        S("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR text must be valid UTF-8");
      }
      return n += a, p;
    }
    if (a > Oe && S("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR container exceeds the frozen envelope domain"), l === 4) return Array.from({ length: a }, () => r(c + 1));
    const d = {};
    let y = null;
    for (let p = 0; p < a; p += 1) {
      const u = n, E = r(c + 1), g = e.subarray(u, n);
      (typeof E != "string" || Object.hasOwn(d, E) || y !== null && i(y, g) >= 0) && S("KDNA_ENVELOPE_SHAPE_INVALID", "CBOR map keys must be unique text in canonical order"), y = g, Object.defineProperty(d, E, {
        value: r(c + 1),
        enumerable: !0,
        writable: !0,
        configurable: !0
      });
    }
    return d;
  }
  const s = r(0);
  return n !== e.length && S("KDNA_ENVELOPE_SHAPE_INVALID", "Trailing CBOR bytes"), s;
}
const he = "kdna.envelope.aead", ue = "0.1.0", L = "READER_CONTAINER_INVALID", Io = "kdna.json", jt = "payload.kdnab", Oo = 67324752, Uo = 33639248, ko = 101010256, Ue = 0, To = 8, hn = 16 * 1024 * 1024, So = 24 * 1024 * 1024, de = 24 * 1024 * 1024, un = 100, dn = 65536, Po = 1024, Bo = hn + 65536, Ko = de + 65536, ke = de, Te = 1e5, vo = 16, Ro = Object.freeze(/* @__PURE__ */ new Set([
  "KDNA_ENVELOPE_PROFILE_UNSUPPORTED",
  "KDNA_ENVELOPE_VERSION_UNSUPPORTED",
  "KDNA_ENVELOPE_ALG_UNSUPPORTED",
  "KDNA_ENVELOPE_WRAP_UNSUPPORTED",
  "KDNA_ENVELOPE_NO_SLOTS",
  "KDNA_ENVELOPE_KDF_MISMATCH",
  "KDNA_KDF_UNSUPPORTED",
  "KDNA_KDF_PARAMS_INVALID",
  "KDNA_ENVELOPE_FIELD_LENGTH",
  "KDNA_ENVELOPE_SHAPE_INVALID",
  "KDNA_KW_INTEGRITY",
  "KDNA_GCM_AUTH_FAILED"
])), ye = new TextDecoder("utf-8", { fatal: !0 }), Se = new TextEncoder();
class At extends Error {
  constructor(e, n, o) {
    super(n), this.name = "EnvelopeError", this.code = e, o !== void 0 && (this.field = o);
  }
}
function _(t, e, n, o) {
  throw new t(e, n, o);
}
function Ho(t) {
  let e = "";
  for (let o = 0; o < t.length; o += 32768)
    e += String.fromCharCode.apply(null, t.subarray(o, o + 32768));
  return btoa(e);
}
function bt(t, e, n, o = "KDNA_ENVELOPE_FIELD_LENGTH", i = At) {
  let r = null;
  if (typeof t == "string")
    try {
      const s = atob(t);
      r = Uint8Array.from(s, (c) => c.charCodeAt(0));
    } catch {
      r = null;
    }
  return (!r || Ho(r) !== t || n !== void 0 && r.length !== n) && _(
    i,
    o,
    `${e} must be canonical base64${n === void 0 ? "" : ` of ${n} bytes`}`,
    e
  ), r;
}
function pe(t) {
  return t instanceof Uint8Array && t.length > 3 && t[0] === 80 && t[1] === 75 && t[2] === 3 && t[3] === 4;
}
const H = (t, e) => t[e] | t[e + 1] << 8, $ = (t, e) => (t[e] | t[e + 1] << 8 | t[e + 2] << 16 | t[e + 3] << 24) >>> 0, yn = new Uint32Array(256);
for (let t = 0; t < 256; t += 1) {
  let e = t;
  for (let n = 0; n < 8; n += 1)
    e = e & 1 ? 3988292384 ^ e >>> 1 : e >>> 1;
  yn[t] = e >>> 0;
}
function Mo(t) {
  let e = 4294967295;
  for (let n = 0; n < t.length; n += 1)
    e = yn[(e ^ t[n]) & 255] ^ e >>> 8;
  return (e ^ 4294967295) >>> 0;
}
const Vo = Object.freeze([
  16,
  17,
  18,
  0,
  8,
  7,
  9,
  6,
  10,
  5,
  11,
  4,
  12,
  3,
  13,
  2,
  14,
  1,
  15
]), Fo = Object.freeze([
  3,
  4,
  5,
  6,
  7,
  8,
  9,
  10,
  11,
  13,
  15,
  17,
  19,
  23,
  27,
  31,
  35,
  43,
  51,
  59,
  67,
  83,
  99,
  115,
  131,
  163,
  195,
  227,
  258
]), Co = Object.freeze([
  0,
  0,
  0,
  0,
  0,
  0,
  0,
  0,
  1,
  1,
  1,
  1,
  2,
  2,
  2,
  2,
  3,
  3,
  3,
  3,
  4,
  4,
  4,
  4,
  5,
  5,
  5,
  5,
  0
]), $o = Object.freeze([
  1,
  2,
  3,
  4,
  5,
  7,
  9,
  13,
  17,
  25,
  33,
  49,
  65,
  97,
  129,
  193,
  257,
  385,
  513,
  769,
  1025,
  1537,
  2049,
  3073,
  4097,
  6145,
  8193,
  12289,
  16385,
  24577
]), jo = Object.freeze([
  0,
  0,
  0,
  0,
  1,
  1,
  2,
  2,
  3,
  3,
  4,
  4,
  5,
  5,
  6,
  6,
  7,
  7,
  8,
  8,
  9,
  9,
  10,
  10,
  11,
  11,
  12,
  12,
  13,
  13
]);
let Yt = null;
function It(t, e, n, o) {
  const i = new Int32Array(16);
  let r = 0, s = 0;
  for (let u = 0; u < e; u += 1) {
    const E = t[u];
    (E < 0 || E > 15) && _(o, L, "Invalid DEFLATE Huffman code length"), i[E] += 1, E > 0 && (r += 1, E > s && (s = E));
  }
  if (r === 0)
    return n !== "allowSingleOrEmpty" && _(o, L, "Empty DEFLATE Huffman table"), { counts: i, symbols: new Int32Array(0), maxLen: 0, fast: null, fastBits: 0, fastMask: 0 };
  let c = 1;
  for (let u = 1; u <= 15; u += 1)
    c = (c << 1) - i[u], c < 0 && _(o, L, "Over-subscribed DEFLATE Huffman table");
  c > 0 && (n === "complete" || r !== 1 || i[1] !== 1) && _(o, L, "Incomplete DEFLATE Huffman table");
  const f = new Int32Array(16);
  for (let u = 1; u < 15; u += 1)
    f[u + 1] = f[u] + i[u];
  const l = new Int32Array(r);
  for (let u = 0; u < e; u += 1) {
    const E = t[u];
    E !== 0 && (l[f[E]] = u, f[E] += 1);
  }
  const h = Math.min(9, s), a = 1 << h, d = new Int32Array(a);
  let y = 0, p = 0;
  for (let u = 1; u <= h; u += 1) {
    const E = i[u];
    for (let g = 0; g < E; g += 1) {
      const A = l[p];
      p += 1;
      let m = 0;
      for (let D = 0; D < u; D += 1)
        m = m << 1 | y >>> D & 1;
      const x = u << 16 | A, N = 1 << u;
      for (let D = m; D < a; D += N)
        d[D] = x;
      y += 1;
    }
    y <<= 1;
  }
  return { counts: i, symbols: l, maxLen: s, fast: d, fastBits: h, fastMask: a - 1 };
}
function Go(t) {
  if (!Yt) {
    const e = new Uint8Array(288);
    e.fill(8, 0, 144), e.fill(9, 144, 256), e.fill(7, 256, 280), e.fill(8, 280, 288);
    const n = new Uint8Array(32);
    n.fill(5), Yt = {
      litLen: It(e, 288, "complete", t),
      dist: It(n, 32, "complete", t)
    };
  }
  return Yt;
}
function zo(t, e, n = At) {
  (!(t instanceof Uint8Array) || t.length === 0 || !Number.isSafeInteger(e) || e < 0) && _(n, L, "Invalid DEFLATE member input");
  const o = Math.max(dn, t.length * un), i = Math.min(e, o);
  let r = 0, s = 0, c = 0;
  function f(E) {
    if (E === 0) return 0;
    for (; c < E; )
      r >= t.length && _(n, L, "Truncated DEFLATE stream"), s |= t[r] << c, r += 1, c += 8;
    const g = s & (1 << E) - 1;
    return s >>>= E, c -= E, g;
  }
  function l() {
    const E = c & 7;
    for (E > 0 && (s >>>= E, c -= E); c >= 8; )
      c -= 8, r -= 1;
    s = 0, c = 0;
  }
  function h(E) {
    for (E.maxLen === 0 && _(n, L, "Invalid DEFLATE Huffman symbol"); c < 15 && r < t.length; )
      s |= t[r] << c, r += 1, c += 8;
    const g = E.fast[s & E.fastMask];
    if (g !== 0) {
      const N = g >>> 16;
      if (N <= c)
        return s >>>= N, c -= N, g & 65535;
      _(n, L, "Truncated DEFLATE stream");
    }
    let A = 0, m = 0, x = 0;
    for (let N = 1; N <= E.maxLen; N += 1) {
      c === 0 && (r >= t.length && _(n, L, "Truncated DEFLATE stream"), s = t[r], r += 1, c = 8), A |= s & 1, s >>>= 1, c -= 1;
      const D = E.counts[N];
      if (A - D < m)
        return E.symbols[x + (A - m)];
      x += D, m = m + D << 1, A <<= 1;
    }
    _(n, L, "Invalid DEFLATE Huffman code");
  }
  let a = Math.min(i, Math.max(256, t.length * 2)), d = new Uint8Array(a), y = 0;
  function p(E) {
    const g = y + E;
    if (g > i && _(n, L, "Container member exceeds uncompressed size or compression ratio limit"), g <= d.length) return;
    let A = d.length === 0 ? 256 : d.length;
    for (; A < g; )
      A = Math.min(i, A * 2);
    const m = new Uint8Array(A);
    m.set(d.subarray(0, y), 0), d = m;
  }
  let u = 0;
  do {
    u = f(1);
    const E = f(2);
    if (E === 0) {
      l(), r + 4 > t.length && _(n, L, "Truncated DEFLATE stored block header");
      const g = t[r] | t[r + 1] << 8, A = t[r + 2] | t[r + 3] << 8;
      r += 4, (g ^ 65535) !== A && _(n, L, "Invalid DEFLATE stored block length complement"), r + g > t.length && _(n, L, "Truncated DEFLATE stored block payload"), g > 0 && (p(g), d.set(t.subarray(r, r + g), y), y += g, r += g);
    } else if (E === 1 || E === 2) {
      let g, A;
      if (E === 1) {
        const m = Go(n);
        g = m.litLen, A = m.dist;
      } else {
        const m = f(5) + 257, x = f(5) + 1, N = f(4) + 4;
        (m > 286 || x > 30) && _(n, L, "Invalid DEFLATE dynamic Huffman header");
        const D = new Uint8Array(19);
        for (let k = 0; k < N; k += 1)
          D[Vo[k]] = f(3);
        const I = It(D, 19, "complete", n), w = m + x, O = new Uint8Array(w);
        let U = 0;
        for (; U < w; ) {
          const k = h(I);
          if (k < 16)
            O[U] = k, U += 1;
          else if (k === 16) {
            U === 0 && _(n, L, "Invalid DEFLATE code length repeat");
            const P = 3 + f(2);
            U + P > w && _(n, L, "DEFLATE code length repeat out of bounds"), O.fill(O[U - 1], U, U + P), U += P;
          } else if (k === 17) {
            const P = 3 + f(3);
            U + P > w && _(n, L, "DEFLATE zero length repeat out of bounds"), U += P;
          } else if (k === 18) {
            const P = 11 + f(7);
            U + P > w && _(n, L, "DEFLATE long zero length repeat out of bounds"), U += P;
          } else
            _(n, L, "Invalid DEFLATE code length symbol");
        }
        O[256] === 0 && _(n, L, "DEFLATE dynamic block missing end-of-block symbol"), g = It(O.subarray(0, m), m, "allowSingle", n), A = It(O.subarray(m, w), x, "allowSingleOrEmpty", n);
      }
      for (; ; ) {
        const m = h(g);
        if (m < 256)
          p(1), d[y] = m, y += 1;
        else {
          if (m === 256)
            break;
          if (m <= 285) {
            const x = m - 257, N = Fo[x] + f(Co[x]), D = h(A);
            D >= 30 && _(n, L, "Invalid DEFLATE distance symbol");
            const I = $o[D] + f(jo[D]);
            I > y && _(n, L, "Invalid DEFLATE back-reference distance"), p(N);
            let w = y - I;
            if (I >= N)
              d.set(d.subarray(w, w + N), y), y += N;
            else
              for (let O = 0; O < N; O += 1)
                d[y] = d[w], y += 1, w += 1;
          } else
            _(n, L, "Invalid DEFLATE literal/length symbol");
        }
      }
    } else
      _(n, L, "Invalid DEFLATE block type");
  } while (!u);
  return l(), r !== t.length && _(n, L, "Trailing bytes after DEFLATE stream"), y === d.length ? d : d.slice(0, y);
}
function pn(t, e = At) {
  (!pe(t) || t.length < 22) && _(e, L, "Not a .kdna container archive");
  let n = -1;
  const o = Math.max(0, t.length - 65557);
  for (let u = t.length - 22; u >= o; u -= 1)
    if ($(t, u) === ko && u + 22 + H(t, u + 20) === t.length) {
      n = u;
      break;
    }
  n < 0 && _(e, L, "Container is missing its central directory");
  const i = H(t, n + 4), r = H(t, n + 6), s = H(t, n + 8), c = H(t, n + 10), f = $(t, n + 12), l = $(t, n + 16);
  (c === 65535 || f === 4294967295 || l === 4294967295) && _(e, L, "Zip64 containers are not supported"), (i !== 0 || r !== 0 || s !== c) && _(e, L, "Multi-disk containers are not supported");
  const h = l + f;
  (c === 0 || c > Po || h > n) && _(e, L, "Container central directory is out of bounds");
  const a = /* @__PURE__ */ new Map(), d = [];
  let y = l, p = 0;
  for (let u = 0; u < c; u += 1) {
    (y + 46 > h || $(t, y) !== Uo) && _(e, L, "Container central directory is malformed");
    const E = H(t, y + 8), g = H(t, y + 10), A = $(t, y + 16), m = $(t, y + 20), x = $(t, y + 24), N = H(t, y + 28), D = H(t, y + 30), I = H(t, y + 32), w = H(t, y + 34), O = $(t, y + 42);
    (m === 4294967295 || x === 4294967295 || O === 4294967295) && _(e, L, "Zip64 containers are not supported"), w !== 0 && _(e, L, "Multi-disk containers are not supported"), E & 9 && _(e, L, "Encrypted or streamed container members are not supported"), g !== Ue && g !== To && _(e, L, "Container member compression method is not supported"), y + 46 + N + D + I > h && _(e, L, "Container member name is out of bounds");
    const U = t.subarray(y + 46, y + 46 + N);
    let k;
    try {
      k = ye.decode(U);
    } catch {
      _(e, L, "Container member name is not valid UTF-8");
    }
    (k.length === 0 || a.has(k)) && _(e, L, "Container member name is empty or duplicated"), y += 46 + N + D + I, (O + 30 > l || $(t, O) !== Oo) && _(e, L, "Container member header is out of bounds");
    const P = H(t, O + 6), G = H(t, O + 8), z = $(t, O + 14), nt = $(t, O + 18), ot = $(t, O + 22), W = H(t, O + 26), rt = H(t, O + 28);
    ((P & 9) !== 0 || G !== g) && _(e, L, "Container local header does not match central directory"), (nt !== m || ot !== x || z !== A) && _(e, L, "Container local header metadata mismatches central directory");
    const X = O + 30 + W + rt, F = X + m;
    (W !== N || O + 30 + W > l || F > l) && _(e, L, "Container member data is out of bounds");
    for (let Z = 0; Z < N; Z += 1)
      t[O + 30 + Z] !== U[Z] && _(e, L, "Container local member name does not match central directory");
    for (let Z = 0; Z < d.length; Z += 1) {
      const [An, _n] = d[Z];
      O < _n && F > An && _(e, L, "Container member entries overlap");
    }
    d.push([O, F]);
    const Y = k === jt ? de : hn;
    (m > (k === jt ? Ko : Bo) || x > Y) && _(e, L, "Container member exceeds maximum allowed size");
    const ge = So - p;
    x > ge && _(e, L, "Container archive exceeds maximum total uncompressed size");
    let _t;
    if (g === Ue)
      m !== x && _(e, L, "Container stored member size mismatch"), _t = Uint8Array.from(t.subarray(X, F));
    else {
      m === 0 && _(e, L, "Compressed container member cannot be empty"), x > dn && x > m * un && _(e, L, "Container member exceeds maximum compression ratio");
      const Z = Math.min(Y, ge, x);
      _t = zo(t.subarray(X, F), Z, e), _t.length !== x && _(e, L, "Inflated container member length mismatches declared size");
    }
    Mo(_t) !== A && _(e, L, "Container member CRC-32 verification failed"), p += _t.length, a.set(k, _t);
  }
  return y !== h && _(e, L, "Container central directory has trailing bytes"), a;
}
function Wo(t, e = At) {
  const n = pn(t, e), o = n.get(Io);
  o || _(e, L, "Container is missing kdna.json");
  const i = n.get(jt);
  i || _(e, L, "Container is missing payload.kdnab");
  let r;
  try {
    r = JSON.parse(ye.decode(o));
  } catch {
    _(e, L, "Container manifest is not valid UTF-8 JSON");
  }
  (!r || typeof r != "object" || Array.isArray(r)) && _(e, L, "Container manifest is not an object");
  const s = r.encryption;
  return (r.payload?.encrypted !== !0 || !s || typeof s != "object" || Array.isArray(s) || r.access !== "licensed" || typeof r.asset_uid != "string") && _(e, L, "Container manifest does not declare an unlockable protected payload"), s.profile !== he && _(
    e,
    "KDNA_ENVELOPE_PROFILE_UNSUPPORTED",
    `Unsupported protection profile: ${String(s.profile)}`
  ), s.profile_version !== ue && _(
    e,
    "KDNA_ENVELOPE_VERSION_UNSUPPORTED",
    `Unsupported protection profile version: ${String(s.profile_version)}`
  ), (JSON.stringify(s.encrypted_entries) !== '["payload.kdnab"]' || r.entitlement?.profile !== "password") && _(e, L, "Container manifest declares an unsupported protected entry set or entitlement"), (typeof r.asset_id != "string" || typeof r.version != "string") && _(e, L, "Container manifest identity fields are incomplete"), {
    envelopeBytes: i,
    manifest: r,
    context: {
      asset_uid: r.asset_uid,
      asset_id: r.asset_id,
      asset_version: r.version,
      entry_path: jt,
      access_mode: "licensed",
      entitlement_profile: "password"
    }
  };
}
function Xo(t, e = At) {
  (!(t instanceof Uint8Array) || t.length === 0 || t.length > ke) && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "CBOR envelope must be a non-empty bounded byte string");
  const n = t;
  let o = 0, i = 0;
  function r(f, l) {
    if (f.length !== l.length) return f.length - l.length;
    for (let h = 0; h < f.length; h += 1)
      if (f[h] !== l[h]) return f[h] - l[h];
    return 0;
  }
  function s(f) {
    i += 1, (i > Te || f > vo || o >= n.length) && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "CBOR exceeds the frozen envelope domain");
    const l = n[o];
    o += 1;
    const h = l >> 5, a = l & 31;
    (![0, 3, 4, 5].includes(h) || a > 27) && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "Unsupported CBOR item in the envelope domain");
    let d = a;
    if (a >= 24) {
      const u = 2 ** (a - 24);
      o + u > n.length && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "Truncated CBOR"), d = 0;
      for (let E = 0; E < u; E += 1) d = d * 256 + n[o + E];
      o += u, (!Number.isSafeInteger(d) || d < (u === 1 ? 24 : 2 ** (8 * (u / 2)))) && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "Non-minimal CBOR head");
    }
    if (h === 0) return d;
    if (h === 3) {
      (d > ke || o + d > n.length) && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "Truncated CBOR text");
      let u;
      try {
        u = ye.decode(n.subarray(o, o + d));
      } catch {
        _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "CBOR text must be valid UTF-8");
      }
      return o += d, u;
    }
    if (d > Te && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "CBOR container exceeds the frozen envelope domain"), h === 4) return Array.from({ length: d }, () => s(f + 1));
    const y = {};
    let p = null;
    for (let u = 0; u < d; u += 1) {
      const E = o, g = s(f + 1), A = n.subarray(E, o);
      (typeof g != "string" || Object.hasOwn(y, g) || p !== null && r(p, A) >= 0) && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "CBOR map keys must be unique text in canonical order"), p = A, Object.defineProperty(y, g, {
        value: s(f + 1),
        enumerable: !0,
        writable: !0,
        configurable: !0
      });
    }
    return y;
  }
  const c = s(0);
  return o !== n.length && _(e, "KDNA_ENVELOPE_SHAPE_INVALID", "Trailing CBOR bytes"), c;
}
function Yo(t, e, n = At) {
  if (typeof e == "string")
    return { aadText: e, aadBytes: Se.encode(e) };
  const o = t ?? {}, i = [
    he,
    ue,
    o.asset_uid,
    o.asset_id,
    o.asset_version,
    o.entry_path,
    o.access_mode,
    o.entitlement_profile
  ];
  i.some((s) => typeof s != "string") && _(n, "KDNA_ENVELOPE_SHAPE_INVALID", "AAD context fields must all be strings");
  const r = i.join(`
`);
  return { aadText: r, aadBytes: Se.encode(r) };
}
function Kt(t, e, n = At) {
  return t instanceof n ? t : typeof t?.code == "string" && Ro.has(t.code) ? new n(t.code, t.message || t.code, t.field) : new n(e, t instanceof Error ? t.message : e);
}
function Zo({ selection: t, now: e = Date.now }) {
  return {
    kind: "consumer_unlock_observation",
    profile: he,
    profile_version: ue,
    selection: t,
    checked_at_ms: e(),
    proof: "observation_not_authority"
  };
}
const En = new TextEncoder(), qo = new Uint32Array([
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
]);
function Jo(t) {
  const e = t instanceof Uint8Array ? t : new Uint8Array(t || 0), n = e.length * 8, o = e.length + 9 + 63 >> 6 << 6, i = new Uint8Array(o);
  i.set(e), i[e.length] = 128;
  const r = new DataView(i.buffer);
  r.setUint32(o - 8, Math.floor(n / 4294967296), !1), r.setUint32(o - 4, n >>> 0, !1);
  let s = 1779033703, c = 3144134277, f = 1013904242, l = 2773480762, h = 1359893119, a = 2600822924, d = 528734635, y = 1541459225;
  const p = new Uint32Array(64);
  for (let u = 0; u < o; u += 64) {
    for (let w = 0; w < 16; w++) p[w] = r.getUint32(u + w * 4, !1);
    for (let w = 16; w < 64; w++) {
      const O = (p[w - 15] >>> 7 | p[w - 15] << 25) ^ (p[w - 15] >>> 18 | p[w - 15] << 14) ^ p[w - 15] >>> 3, U = (p[w - 2] >>> 17 | p[w - 2] << 15) ^ (p[w - 2] >>> 19 | p[w - 2] << 13) ^ p[w - 2] >>> 10;
      p[w] = p[w - 16] + O + p[w - 7] + U >>> 0;
    }
    let E = s, g = c, A = f, m = l, x = h, N = a, D = d, I = y;
    for (let w = 0; w < 64; w++) {
      const O = (x >>> 6 | x << 26) ^ (x >>> 11 | x << 21) ^ (x >>> 25 | x << 7), U = x & N ^ ~x & D, k = I + O + U + qo[w] + p[w] >>> 0, P = (E >>> 2 | E << 30) ^ (E >>> 13 | E << 19) ^ (E >>> 22 | E << 10), G = E & g ^ E & A ^ g & A, z = P + G >>> 0;
      I = D, D = N, N = x, x = m + k >>> 0, m = A, A = g, g = E, E = k + z >>> 0;
    }
    s = s + E >>> 0, c = c + g >>> 0, f = f + A >>> 0, l = l + m >>> 0, h = h + x >>> 0, a = a + N >>> 0, d = d + D >>> 0, y = y + I >>> 0;
  }
  return [s, c, f, l, h, a, d, y].map((u) => u.toString(16).padStart(8, "0")).join("");
}
function Qo(t) {
  const e = t?.kdf_params?.salt;
  if (typeof e != "string" || !e.length) return null;
  let n;
  try {
    n = bt(e, "salt", void 0, B);
  } catch {
    n = En.encode(e);
  }
  return Jo(n).slice(0, 16);
}
function Ee(t) {
  return Xo(t, B);
}
async function tr({ envelope: t, ...e } = {}) {
  const n = t instanceof ArrayBuffer ? new Uint8Array(t) : t instanceof Uint8Array ? t : null, o = n ? Ee(n) : t;
  return Lo({ envelope: o, ...e });
}
function ir(t) {
  return pn(t, B);
}
function gn(t) {
  return Wo(t, B);
}
function er(t) {
  let e = t, n = null;
  if (pe(t)) {
    const r = gn(t);
    e = r.envelopeBytes, n = r.context;
  }
  const o = Ee(e);
  return ae(o, { slotIndex: 0 }), { slots: o.key_slots.map((r, s) => ({
    slotIndex: s,
    slot: r.slot,
    kdf_profile: r.kdf_profile,
    saltHash: Qo(r)
  })), context: n };
}
function nr(t) {
  if (t == null) return null;
  if (typeof t != "object" || Array.isArray(t))
    throw new TypeError("cryptoAdapter must be an object or null");
  const e = typeof t.unlockEnvelope == "function", n = typeof t.deriveKek == "function";
  if (!e && !n)
    throw new TypeError("cryptoAdapter must provide unlockEnvelope or deriveKek");
  for (const o of ["unlockEnvelope", "deriveKek", "unwrapKey", "decryptAesGcm", "sha256"])
    if (t[o] !== void 0 && typeof t[o] != "function")
      throw new TypeError(`cryptoAdapter.${o} must be a function`);
  return t;
}
async function or({
  cryptoAdapter: t,
  envelope: e,
  password: n,
  context: o,
  aad: i,
  slotIndex: r,
  capabilities: s,
  now: c
}) {
  const f = e instanceof ArrayBuffer ? new Uint8Array(e) : e instanceof Uint8Array ? e : null, l = f ? Ee(f) : e, { slot: h, selection: a } = ae(l, { slotIndex: r }), { aadText: d, aadBytes: y } = Yo(o, i, B);
  if (typeof n != "string")
    throw new B("KDNA_KDF_PARAMS_INVALID", "The supplied password must be a UTF-8 string");
  if (h.kdf_profile === "argon2id" && !s.argon2id)
    throw new B("KDNA_KDF_UNSUPPORTED", "argon2id is unsupported in this build");
  let p;
  if (typeof t.unlockEnvelope == "function") {
    let u;
    try {
      u = await t.unlockEnvelope({
        envelope: l,
        envelopeBytes: f,
        password: n,
        context: o,
        aad: d,
        aadBytes: y,
        slot: h,
        slotIndex: r,
        selection: a,
        capabilities: s
      });
    } catch (E) {
      throw Kt(E, "READER_UNLOCK_FAILED", B);
    }
    if (!(u?.plaintext instanceof Uint8Array))
      throw new B("READER_UNLOCK_FAILED", "cryptoAdapter.unlockEnvelope must return a Uint8Array plaintext");
    p = Uint8Array.from(u.plaintext);
  } else {
    const u = En.encode(n), E = bt(h.kdf_params.salt, "salt", 16, "KDNA_KDF_PARAMS_INVALID", B);
    let g;
    try {
      g = await t.deriveKek({
        password: n,
        passwordBytes: u,
        slot: h,
        salt: E,
        kdfProfile: h.kdf_profile,
        kdfParams: h.kdf_params,
        capabilities: s
      });
    } catch (I) {
      throw Kt(I, "KDNA_KDF_PARAMS_INVALID", B);
    } finally {
      u.fill(0), E.fill(0);
    }
    if (!(g instanceof Uint8Array) || g.length !== 32)
      throw g instanceof Uint8Array && g.fill(0), new B("KDNA_ENVELOPE_FIELD_LENGTH", "KEK must be 32 bytes", "kek");
    const A = bt(h.wrapped_key, "wrapped_key", 40, "KDNA_ENVELOPE_FIELD_LENGTH", B);
    let m;
    try {
      const I = typeof t.unwrapKey == "function" ? await t.unwrapKey({ kek: g, wrappedKey: A }) : ln(g).decrypt(A);
      if (!(I instanceof Uint8Array) || I.length !== 32)
        throw I instanceof Uint8Array && I.fill(0), new B("KDNA_KW_INTEGRITY", "AES-256-KW integrity check failed");
      m = Uint8Array.from(I), I !== m && I.fill(0);
    } catch (I) {
      throw Kt(I, "KDNA_KW_INTEGRITY", B);
    } finally {
      g.fill(0);
    }
    const x = bt(l.iv, "iv", 12, "KDNA_ENVELOPE_FIELD_LENGTH", B), N = bt(l.tag, "tag", 16, "KDNA_ENVELOPE_FIELD_LENGTH", B), D = bt(l.ciphertext, "ciphertext", void 0, "KDNA_ENVELOPE_FIELD_LENGTH", B);
    try {
      let I;
      if (typeof t.decryptAesGcm == "function")
        I = await t.decryptAesGcm({ cek: m, iv: x, tag: N, ciphertext: D, aad: d, aadBytes: y });
      else {
        const w = new Uint8Array(D.length + N.length);
        w.set(D, 0), w.set(N, D.length), I = cn(m, x, y).decrypt(w);
      }
      if (!(I instanceof Uint8Array))
        throw new B("KDNA_GCM_AUTH_FAILED", "AES-256-GCM authentication failed");
      p = Uint8Array.from(I);
    } catch (I) {
      throw Kt(I, "KDNA_GCM_AUTH_FAILED", B);
    } finally {
      m.fill(0);
    }
  }
  return {
    plaintext: p,
    observation: Zo({ selection: a, now: c })
  };
}
function sr({
  capabilities: t = { argon2id: !0 },
  cryptoAdapter: e = null,
  now: n = Date.now
} = {}) {
  const o = nr(e);
  return Object.freeze({
    async unlockAsset({ envelopeBytes: i, password: r, context: s = null, aad: c, slotIndex: f = 0 }) {
      let l = i, h = s;
      if (pe(i)) {
        const a = gn(i);
        l = a.envelopeBytes, h = a.context;
      }
      return o ? or({
        cryptoAdapter: o,
        envelope: l,
        password: r,
        context: h,
        aad: c,
        slotIndex: f,
        capabilities: t,
        now: n
      }) : tr({ envelope: l, password: r, context: h, aad: c, slotIndex: f, capabilities: t, now: n });
    },
    async inspect({ envelopeBytes: i }) {
      return er(i);
    }
  });
}
export {
  B as EnvelopeError,
  So as MAX_ARCHIVE_UNCOMPRESSED_BYTES,
  de as MAX_ENVELOPE_CBOR_BYTES,
  hn as MAX_MEMBER_UNCOMPRESSED_BYTES,
  _o as bytesToBase64,
  sr as createUnlockAdapter,
  Ee as decodeEnvelopeCbor,
  mo as deriveKek,
  er as inspectUnlock,
  pe as isContainerBytes,
  gn as locateProtectedEntry,
  ir as readContainerMembers,
  tr as unlockPayload,
  nr as validateCryptoAdapter,
  ae as validateEnvelope
};
