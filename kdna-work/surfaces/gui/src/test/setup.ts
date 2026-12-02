// jsdom under Node 26 does not expose `localStorage` (Node's own experimental
// localStorage requires the --localstorage-file flag). Provide an in-memory
// shim so components that read/write localStorage don't crash in tests.
if (typeof globalThis.localStorage === "undefined") {
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, "localStorage", {
    value: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => {
        store.set(k, String(v));
      },
      removeItem: (k: string) => {
        store.delete(k);
      },
      clear: () => {
        store.clear();
      },
      key: (i: number) => [...store.keys()][i] ?? null,
      get length() {
        return store.size;
      },
    },
    configurable: true,
  });
}

export {};

// Default jsdom OS locale for unit tests (overridable via vi.spyOn(navigator, "languages", "get")
// or setLanguage("en") in locale-specific tests). Production code in `src/i18n.ts` detects the
// real OS/browser locale automatically.
if (typeof navigator !== "undefined") {
  Object.defineProperty(navigator, "language", {
    get: () => "zh-CN",
    configurable: true,
  });
  Object.defineProperty(navigator, "languages", {
    get: () => ["zh-CN", "en-US"],
    configurable: true,
  });
}

// jsdom has no canvas implementation: `HTMLCanvasElement.prototype.getContext` logs "Not
// implemented" and returns null, which makes xterm.js (the 终端 tab's emulator, step 18 / D32)
// fail while it measures its cell size — so `TerminalPanel` would honestly report "没起来" in a
// unit test even though nothing is wrong with it. Stub ONLY the 2d measurement surface xterm
// asks for. This is a jsdom gap, not a product behaviour: the emulator's real rendering is
// asserted in a real browser by `scripts/gui_visual_check.cjs`.
const canvasProto = (globalThis as any).HTMLCanvasElement?.prototype;
if (canvasProto) {
  canvasProto.getContext = () => ({
    measureText: (text: string) => ({ width: (text?.length ?? 0) * 7 }),
    fillText: () => {},
    fillRect: () => {},
    clearRect: () => {},
    save: () => {},
    restore: () => {},
    translate: () => {},
    scale: () => {},
    setTransform: () => {},
    createLinearGradient: () => ({ addColorStop: () => {} }),
    getImageData: () => ({ data: new Uint8ClampedArray(4) }),
    putImageData: () => {},
    drawImage: () => {},
    font: "",
    fillStyle: "",
    globalAlpha: 1,
    globalCompositeOperation: "source-over",
  });
}

// jsdom has no `window.matchMedia` either, and xterm.js asks it whether the browser is in
// high-contrast mode while it opens. Same reasoning as the canvas stub above: a jsdom gap, not a
// product behaviour (no preference is claimed — `matches: false` is what a normal window reports).
if (typeof (globalThis as any).matchMedia !== "function") {
  (globalThis as any).matchMedia = (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  });
}
