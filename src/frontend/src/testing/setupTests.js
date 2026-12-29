import "@testing-library/jest-dom/vitest";
import { vi } from "vitest";

// jsdom exposes plain arrays for track lists. Browsers expose EventTargets.
for (const name of ["textTracks", "audioTracks", "videoTracks"]) {
  const lists = new WeakMap();
  Object.defineProperty(HTMLMediaElement.prototype, name, {
    configurable: true,
    get() {
      if (!lists.has(this)) lists.set(this, Object.assign(new EventTarget(), {length: 0, [Symbol.iterator]: Array.prototype.values}));
      return lists.get(this);
    },
  });
}

window.matchMedia = query => ({
  media: query, matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
});

HTMLCanvasElement.prototype.getContext = vi.fn(function getContext(type) {
  if (type !== "2d") {
    return null;
  }
  return {
    canvas: this,
    save: vi.fn(),
    restore: vi.fn(),
    scale: vi.fn(),
    rotate: vi.fn(),
    translate: vi.fn(),
    setTransform: vi.fn(),
    resetTransform: vi.fn(),
    clearRect: vi.fn(),
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    beginPath: vi.fn(),
    closePath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    bezierCurveTo: vi.fn(),
    quadraticCurveTo: vi.fn(),
    arc: vi.fn(),
    rect: vi.fn(),
    fill: vi.fn(),
    stroke: vi.fn(),
    clip: vi.fn(),
    fillText: vi.fn(),
    strokeText: vi.fn(),
    setLineDash: vi.fn(),
    getLineDash: vi.fn(() => []),
    measureText: vi.fn((text) => ({ width: String(text).length * 6 })),
    createLinearGradient: vi.fn(() => ({
      addColorStop: vi.fn(),
    })),
  };
});

global.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
};

