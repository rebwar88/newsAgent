import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { alarm, channelsOf, delivery, lastPost, quietMinute, tick, turn } from "./worker.js";

const NOW = Date.parse("2026-12-26T12:02:00Z");
const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

const page = (id, at) => `<div data-post="alarabiya/${id - 1}"><time datetime="2026-12-26T11:00:00+00:00"></time></div>`
  + `<div data-post="alarabiya/${id}"><time datetime="${at}"></time></div>`;
const fresh = () => ({ channels: ["alarabiya"], channelsAt: NOW, posts: { alarabiya: 10 }, alarms: {} });
const env = { GITHUB_TOKEN: "g", ALERT_BOT_TOKEN: "t", ENROLL_CODE: "code-1" };

/** Answers every address the watcher uses; returns what was started and sent. */
function world({ post = page(11, "2026-12-26T12:01:30+00:00"), pna = 200, updated = "2026-12-26T12:00:00Z",
  job = { status: "completed", conclusion: "success", started_at: "2026-12-26T11:57:00Z" },
  dispatch = 204, updates = [], telegram = true } = {}) {
  const calls = { dispatched: [], sent: [], channels: [] };
  globalThis.fetch = async (url, options = {}) => {
    if (url.includes("hostingersite.com")) return new Response("", { status: pna });
    if (url.includes("t.me/s/")) { calls.channels.push(url); return new Response(post); }
    if (url.endsWith("/dispatches")) { calls.dispatched.push(JSON.parse(options.body)); return new Response(null, { status: dispatch }); }
    if (url.includes("/jobs")) return Response.json({ jobs: [{ name: "run-news-bot", ...job }] });
    if (url.includes("/runs?")) return Response.json({ workflow_runs: [{ id: 1, status: "completed", conclusion: "success", updated_at: updated }] });
    if (url.includes("getUpdates")) return Response.json({ ok: true, result: updates });
    if (url.includes("sendMessage")) {
      if (telegram) calls.sent.push(JSON.parse(options.body));
      return Response.json({ ok: telegram, result: {} });
    }
    throw new Error(url);
  };
  return calls;
}

test("a new post starts a delivery round that runs no intake", async () => {
  const calls = world();
  const state = fresh();
  await tick(env, state, NOW);
  assert.deepEqual(calls.dispatched, [{ ref: "main", inputs: { after_intake: "true" } }]);
  assert.match(calls.channels[0], /alarabiya\?after=10$/);
  assert.equal(state.posts.alarabiya, 11);
  await tick(env, state, NOW + 60_000);
  assert.equal(calls.dispatched.length, 1);
});

test("nothing starts when it is not needed", async () => {
  for (const [name, options, now] of [
    ["no new post", { post: "<html></html>" }, NOW],
    ["the last round already read it", { post: page(11, "2026-12-26T11:55:00+00:00") }, NOW],
    ["a round is running", { job: { status: "in_progress", conclusion: null, started_at: "2026-12-26T12:00:10Z" } }, NOW],
    ["the regular round is due", {}, NOW + 2 * 60_000]]) {
    const calls = world(options);
    await tick(env, fresh(), now);
    assert.equal(calls.dispatched.length, 0, name);
  }
});

test("without its key the watcher reads no channels and starts nothing", async () => {
  const calls = world();
  await tick({}, fresh(), NOW);
  assert.deepEqual([calls.channels.length, calls.dispatched.length], [0, 0]);
});

test("PNA alarm comes once after five failed minutes, and once when it is back", async () => {
  const state = { ...fresh(), chat: 7 };
  let calls = world({ pna: 503, post: "" });
  for (let i = 0; i < 4; i++) await tick(env, state, NOW);
  assert.equal(calls.sent.length, 0);
  for (let i = 0; i < 3; i++) await tick(env, state, NOW);
  assert.equal(calls.sent.length, 1);
  assert.equal(calls.sent[0].chat_id, 7);
  calls = world({ post: "" });
  for (let i = 0; i < 2; i++) await tick(env, state, NOW);
  assert.equal(calls.sent.length, 1);
});

test("an alarm Telegram did not accept is sent again", async () => {
  const state = { ...fresh(), chat: 7 };
  world({ updated: "2026-12-26T11:20:00Z", post: "", telegram: false });
  await tick(env, state, NOW);
  const calls = world({ updated: "2026-12-26T11:20:00Z", post: "" });
  await tick(env, state, NOW);
  await tick(env, state, NOW);
  assert.equal(calls.sent.length, 1);
});

test("an unknown answer changes no alarm", () => {
  const state = { alarms: { news: { fails: 1, on: true } } };
  assert.equal(alarm(state, "news", undefined), null);
  assert.deepEqual(state.alarms.news, { fails: 1, on: true });
});

test("only a private message with the code receives the alarms", async () => {
  const message = (text, type = "private", id = 5) => ({ update_id: id, message: { text, chat: { id, type } } });
  const state = fresh();
  world({ post: "", updates: [message("hello"), message("code-1", "group", 6)] });
  await tick(env, state, NOW);
  assert.equal(state.chat, undefined);
  world({ post: "", updates: [message("/start code-1", "private", 8)] });
  await tick(env, state, NOW);
  assert.equal(state.chat, 8);
});

test("a GitHub failure does not stop the PNA alarm", async () => {
  const state = { ...fresh(), chat: 7 };
  const calls = world({ pna: 503 });
  const answer = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    if (url.includes("github.com")) throw new Error("down");
    return answer(url, options);
  };
  for (let i = 0; i < 6; i++) await tick(env, state, NOW);
  assert.equal(calls.sent.length, 1);
});

test("a refused key is reported", async () => {
  const state = { ...fresh(), chat: 7 };
  const calls = world({ dispatch: 403 });
  for (let i = 0; i < 3; i++) {
    state.posts = { alarabiya: 10 };
    await tick(env, state, NOW);
    await tick(env, state, NOW); // nothing new, so nothing is learned about the key
  }
  assert.equal(calls.sent.length, 1);
});

test("small readers", () => {
  assert.deepEqual(lastPost(page(11, "2026-12-26T12:01:30+00:00")), { id: 11, at: Date.parse("2026-12-26T12:01:30Z") });
  assert.equal(lastPost("<html></html>"), null);
  assert.deepEqual([0, 1, 3, 4].map((m) => quietMinute(NOW + (m - 2) * 60_000)), [true, false, false, true]);
  assert.deepEqual(channelsOf({ agents: [
    { sources: [{ type: "telegram", channel: "a" }, { type: "rss", url: "x" }] },
    { enabled: false, sources: [{ type: "telegram", channel: "b" }] }, {}] }), ["a"]);
  assert.equal(delivery([{ name: "health", status: "in_progress" }]).busy, false);
});

test("a long channel list is read in turns, and few whole pages at a time", () => {
  const channels = Array.from({ length: 50 }, (_, i) => `c${i}`);
  const state = { channels, posts: Object.fromEntries(channels.map((name) => [name, 1])) };
  assert.equal(new Set([...turn(state), ...turn(state), ...turn(state)]).size, 50);
  assert.equal(turn({ channels, posts: {} }).length, 3);
});
