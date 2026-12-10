import { describe, expect, it } from "vitest";
import { bytes, duration, percent, speed } from "./format";

describe("format", () => {
  it("bytes", () => {
    expect(bytes(null)).toBe("?");
    expect(bytes(0)).toBe("0 B");
    expect(bytes(999)).toBe("999 B");
    expect(bytes(1500)).toBe("1.50 KB");
    expect(bytes(12_345_678)).toBe("12.3 MB");
    expect(bytes(4_700_000_000)).toBe("4.70 GB");
  });
  it("speed and duration", () => {
    expect(speed(0)).toBe("");
    expect(speed(2_000_000)).toBe("2.00 MB/s");
    expect(duration(null)).toBe("");
    expect(duration(42)).toBe("42s");
    expect(duration(125)).toBe("2m 05s");
    expect(duration(3725)).toBe("1h 02m");
  });
  it("percent", () => {
    expect(percent(50, 200)).toBe(25);
    expect(percent(5, null)).toBe(0);
    expect(percent(500, 200)).toBe(100);
  });
});
