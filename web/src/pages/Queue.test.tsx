import { describe, expect, it } from "vitest";
import type { PackageView } from "../lib/types";
import { postStateText, waitLabel } from "./Queue";

const pkg = (over: Partial<PackageView>): PackageView => ({
  id: 1,
  name: "P",
  dir: "1-p",
  priority: 1,
  paused: false,
  status: "done",
  error: null,
  size: 0,
  bytes_done: 0,
  speed: 0,
  eta: null,
  counts: {},
  links: [],
  files: [],
  created_at: "",
  finished_at: null,
  ...over,
});

describe("post-state line", () => {
  it("is hidden when there is nothing to extract", () => {
    expect(postStateText(pkg({ post_state: "none" }))).toBeNull();
    expect(postStateText(pkg({ post_state: "skipped", post_detail: { reason: "no archives" } }))).toBeNull();
  });

  it("shows live extraction progress", () => {
    const text = postStateText(pkg({ post_state: "extracting" }), {
      package_id: 1,
      archive: "multi5.part1.rar",
      index: 0,
      total: 2,
      percent: 42,
    });
    expect(text).toBe("Extracting multi5.part1.rar… 42% (1 of 2)");
  });

  it("explains results and failures", () => {
    expect(postStateText(pkg({ post_state: "extracted", post_detail: { extracted: 1 } }))).toBe(
      "Extracted 1 archive",
    );
    const wrong = pkg({
      post_state: "wrong_password",
      post_detail: {
        archives: [
          {
            name: "a.part1.rar",
            state: "wrong_password",
            detail: "a.part1.rar: no password matched (tried 2 passwords)",
            file_count: 0,
            password_used: false,
            nested: [],
          },
        ],
      },
    });
    expect(postStateText(wrong)).toBe("Wrong password: a.part1.rar: no password matched (tried 2 passwords)");
    expect(postStateText(pkg({ post_state: "corrupt" }))).toBe("Archive corrupt or incomplete");
  });

  it("labels quota waits", () => {
    expect(waitLabel("quota")).toBe("Quota exceeded, retrying in");
    expect(waitLabel("backoff")).toBe("retry in");
  });
});
