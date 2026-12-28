// spa-navigation.js drives the real DOM through a real jQuery; only the server
// (fetch, and jQuery's transport) is a stand-in.

import { readFileSync } from "node:fs";
import path from "node:path";
import $ from "jquery";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const SCRIPT = path.join(import.meta.dirname, "../../ganja/static/spa-navigation.js");

const page = (name) => ({
  ok: true,
  text: async () => `<title>${name}</title><main id="page">${name}</main>`,
});
const settled = () => new Promise((resolve) => setTimeout(resolve, 5));

beforeAll(async () => {
  Object.assign(window, {
    $,
    jQuery: $,
    ganjaConfig: { basePath: "" },
    translations: {
      requestFailed: "failed",
      notReachable: "unreachable",
      invalidName: "bad name",
    },
    setSessionRibbon: () => {},
    scrollTo: () => {},
  });
  document.body.innerHTML = `
    <a href="/queue" id="to-queue">Queue</a>
    <a href="/browse" id="to-browse">Songs</a>
    <main id="page">Home</main>
    <div class="modal" id="text-prompt-modal">
      <input id="text-prompt-input"><p id="text-prompt-help"></p>
      <button id="text-prompt-secondary"></button><button id="text-prompt-ok"></button>
    </div>`;
  window.eval(readFileSync(SCRIPT, "utf8"));
  await settled(); // jQuery's ready
});

beforeEach(() => {
  window.showNotification = vi.fn();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("moving between pages", () => {
  // Answers each address when told to, as a slow server would.
  const slowServer = () => {
    const answers = {};
    vi.stubGlobal("fetch", (url, { signal }) =>
      new Promise((resolve, reject) => {
        answers[url.split("?")[0]] = () => resolve(page(url.split("?")[0]));
        signal.addEventListener("abort", () =>
          reject(new DOMException("superseded", "AbortError")),
        );
      }),
    );
    return answers;
  };

  it("swaps the page in and moves the address", async () => {
    vi.stubGlobal("fetch", async () => page("Queue page"));

    $("#to-queue")[0].click();
    await settled();

    expect($("#page").text()).toBe("Queue page");
    expect(window.location.pathname).toBe("/queue");
  });

  it("goes to the last page asked for, not the first", async () => {
    const answers = slowServer();

    window.history.replaceState({ path: "/" }, "", "/");
    window.spaNavigation.setCurrentPath("/");
    $("#to-queue")[0].click();
    $("#to-browse")[0].click();
    answers["/queue"]();
    answers["/browse"]();
    await settled();

    expect($("#page").text()).toBe("/browse");
    expect(window.location.pathname).toBe("/browse");
  });

  it("does not let a re-render hold up someone leaving the page", async () => {
    const answers = slowServer();

    $("#to-queue")[0].click();
    await window.spaNavigation.rerender();
    answers["/queue"]();
    await settled();

    expect($("#page").text()).toBe("/queue");
  });

  it("leaves a link opened in a new tab to the browser", () => {
    const fetched = vi.fn();
    vi.stubGlobal("fetch", fetched);
    const click = new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true });
    // jsdom cannot open one, so stop it there.
    window.addEventListener("click", (e) => {
      expect(e.defaultPrevented).toBe(false);
      e.preventDefault();
    }, { once: true });

    $("#to-browse")[0].dispatchEvent(click);

    expect(fetched).not.toHaveBeenCalled();
    expect.assertions(2);
  });
});

describe("a request that fails", () => {
  const fail = async (status, reply, settings = {}) => {
    $.ajaxTransport("+*", () => ({
      send: (headers, done) =>
        done(status, "error", { text: JSON.stringify(reply) }, "Content-Type: application/json"),
      abort: () => {},
    }));
    await new Promise((resolve) => $.ajax({ url: "/api/x", method: "POST", ...settings }).always(() => resolve()));
    return window.showNotification.mock.calls.map(([message]) => message);
  };

  it.each([
    [422, { errors: { form: { name: ["Invalid singer name"] } } }, "Invalid singer name"],
    [409, { error: "That name is already taken" }, "That name is already taken"],
    [500, {}, "failed"],
    [0, {}, "unreachable"],
  ])("says why (%i)", async (status, reply, message) => {
    expect(await fail(status, reply)).toEqual([message]);
  });

  it("is not reported twice, nor for what a page polls", async () => {
    expect(await fail(500, {}, { global: false })).toEqual([]);
    expect(await fail(500, {}, { method: "GET" })).toEqual([]);
  });
});

describe("naming a singer", () => {
  it("refuses a name nobody could queue under", async () => {
    const named = vi.fn();
    window.promptForIdentity({}).done(named);

    $("#text-prompt-input").val("<3 Anna").trigger("input");
    $("#text-prompt-ok")[0].click();
    expect($("#text-prompt-help").text()).toBe("bad name");
    expect(named).not.toHaveBeenCalled();

    $("#text-prompt-input").val("Anna").trigger("input");
    $("#text-prompt-ok")[0].click();
    expect(named).toHaveBeenCalledWith({ name: "Anna" });
  });
});
