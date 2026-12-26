// Cloudflare Worker "newsagent-watch". Runs every minute, has no public address.
//
// 1. Starts a newsAgent round as soon as a watched Telegram channel has a new
//    post, instead of waiting for the next five-minute round.
// 2. Sends one Telegram message when PNA or newsAgent stops, and one when it
//    works again.
//
// newsAgent's own five-minute rounds do not depend on it. Secrets, set in
// Cloudflare only: GITHUB_TOKEN (Actions on this repository), ALERT_BOT_TOKEN,
// ENROLL_CODE. Each part stays off until its secret exists.

const REPO = "rebwar88/newsAgent";
const ACTIONS = `https://api.github.com/repos/${REPO}/actions`;
const WORKFLOW = `${ACTIONS}/workflows/news_bot.yml`;
const AGENTS = `https://raw.githubusercontent.com/${REPO}/main/agents.json`;
const PNA = "https://lightslategrey-ibex-825511.hostingersite.com/login";
const DELIVERY_JOB = "run-news-bot";

const MINUTE = 60_000;
const SETUP = 30_000; // a round installs its tools before it reads the sources
const PNA_FAILS = 5; // minutes in a row, so a short network drop is not an alarm
const NEWS_SILENT = 30 * MINUTE;
const GITHUB_FAILS = 3;
// Free plan: 50 requests and 10 ms of processor time a run. A channel read for
// the first time sends its whole page; later only what came after a known post.
const PER_RUN = 20;
const FIRST_READS = 3;

const TEXT = {
  pna: ["🔴 PNA ناکرێتەوە. پێنج خولەکە وەڵام ناداتەوە.", "🟢 PNA دووبارە کار دەکات."],
  news: ["🔴 newsAgent ٣٠ خولەکە هیچ خولێکی سەرکەوتووی نەبووە. لەوانەیە هەواڵی نوێ نەگات.",
    "🟢 newsAgent دووبارە بە سەرکەوتوویی کار دەکات."],
  github: ["🟠 کلیلی GitHubی پاسەوانەکە کار ناکات. هەواڵ هەر دەگات، بەڵام تەنها هەر ٥ خولەک جارێک.",
    "🟢 کلیلی GitHubی پاسەوانەکە دووبارە کار دەکات."],
};

/** Telegram channels in agents.json that belong to an enabled agent. */
export function channelsOf(config) {
  const names = config.agents.filter((agent) => agent.enabled !== false)
    .flatMap((agent) => agent.sources || [])
    .filter((source) => source.type === "telegram").map((source) => source.channel);
  return [...new Set(names)];
}

/** Id and time of the last post on a public channel page, or null. */
export function lastPost(html) {
  const post = html.lastIndexOf('data-post="');
  if (post < 0) return null;
  const id = Number(html.slice(post + 11, html.indexOf('"', post + 11)).split("/")[1]);
  const stamp = html.indexOf('<time datetime="', post);
  const at = stamp < 0 ? NaN : Date.parse(html.slice(stamp + 16, html.indexOf('"', stamp + 16)));
  return id && at ? { id, at } : null;
}

/** The regular round starts on every fifth minute: leave the minute before it alone. */
export function quietMinute(now) {
  const minute = new Date(now).getUTCMinutes() % 5;
  return minute === 0 || minute === 4;
}

/** What the newest delivery jobs say: is one waiting or running, and when did the last one start? */
export function delivery(jobs) {
  const rounds = jobs.filter((job) => job.name === DELIVERY_JOB && job.conclusion !== "skipped");
  return {
    busy: rounds.some((job) => job.status !== "completed"),
    startedAt: Math.max(0, ...rounds.map((job) => Date.parse(job.started_at) || 0)),
  };
}

/** Update one alarm; returns the message to send, if any. `bad` undefined means not known now. */
export function alarm(state, name, bad, limit = 1) {
  if (bad === undefined) return null;
  const entry = (state.alarms[name] ||= { fails: 0, on: false });
  entry.fails = bad ? entry.fails + 1 : 0;
  if (!entry.on && entry.fails >= limit) return { name, on: true, text: TEXT[name][0] };
  if (entry.on && !bad) return { name, on: false, text: TEXT[name][1] };
  return null;
}

async function get(url, options = {}) {
  return fetch(url, { signal: AbortSignal.timeout(10_000), ...options });
}

async function runs(env, query) {
  const response = await get(`${WORKFLOW}/runs?exclude_pull_requests=true&${query}`, { headers: github(env) })
    .catch(() => null);
  return { status: response?.status, list: response?.ok ? (await response.json()).workflow_runs : null };
}

function github(env) {
  const headers = { "User-Agent": "newsagent-watch", Accept: "application/vnd.github+json" };
  if (env.GITHUB_TOKEN) headers.Authorization = `Bearer ${env.GITHUB_TOKEN}`;
  return headers;
}

async function telegram(env, method, body) {
  const response = await get(`https://api.telegram.org/bot${env.ALERT_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!result.ok) throw new Error(`telegram ${method} ${response.status}`);
  return result.result;
}

/** The alarms go to the one person who sends the bot the private code. */
async function enroll(env, state) {
  if (state.chat || !env.ENROLL_CODE) return;
  const updates = await telegram(env, "getUpdates", { offset: state.offset || 0, timeout: 0 });
  for (const update of updates) {
    state.offset = update.update_id + 1;
    const message = update.message;
    if (message?.chat.type === "private" && message.text?.trim().endsWith(env.ENROLL_CODE)) {
      state.chat = message.chat.id;
      await telegram(env, "sendMessage", { chat_id: state.chat,
        text: "✅ ئاگادارکردنەوە چالاک بوو. ئەگەر PNA یان newsAgent بوەستێت، لێرە پەیامت بۆ دێت." });
      return;
    }
  }
}

async function pnaIsDown() {
  try {
    const response = await get(PNA, { redirect: "manual" });
    await response.body?.cancel();
    return response.status !== 200;
  } catch {
    return true;
  }
}

/** Channels to read now. A long list is read in turns. */
export function turn(state) {
  const from = (state.turn || 0) % (state.channels.length || 1);
  const picked = [...state.channels.slice(from), ...state.channels.slice(0, from)].slice(0, PER_RUN);
  state.turn = from + picked.length;
  let first = 0;
  return picked.filter((channel) => state.posts[channel] || first++ < FIRST_READS);
}

async function newPosts(state, since) {
  const found = [];
  let unread = 0;
  await Promise.all(turn(state).map(async (channel) => {
    const known = state.posts[channel];
    try {
      const response = await get(`https://t.me/s/${channel}${known ? `?after=${known}` : ""}`,
        { redirect: "manual" });
      if (response.status !== 200) { unread++; await response.body?.cancel(); return; }
      const post = lastPost(await response.text());
      if (!post || post.id <= (known || 0)) return;
      state.posts[channel] = post.id;
      if (post.at > since) found.push(channel);
    } catch {
      unread++;
    }
  }));
  return { found, unread };
}

/** Start a round when a channel has a post the last round could not have read.
 * Returns true when GitHub refused the key, false when it accepted a start. */
async function speedUp(env, state, now, log) {
  if (!env.GITHUB_TOKEN || quietMinute(now) || now - (state.startedAt || 0) <= 2 * MINUTE) return undefined;
  if (!state.channels.length || now - state.channelsAt > 60 * MINUTE) {
    const response = await get(AGENTS);
    if (response.ok) {
      state.channels = channelsOf(await response.json());
      state.channelsAt = now;
    }
  }

  const latest = await runs(env, "per_page=6");
  log.github = latest.status ?? "no answer";
  if (latest.status === 401) return true;
  const recent = (latest.list || []).filter((run) => run.conclusion !== "skipped").slice(0, 3);
  const pages = await Promise.all(recent.map((run) =>
    get(`${ACTIONS}/runs/${run.id}/jobs`, { headers: github(env) }).then((page) => page.json())));
  const last = delivery(pages.flatMap((page) => page.jobs || []));
  log.busy = last.busy;
  if (last.busy || !last.startedAt) return undefined;

  Object.assign(log, await newPosts(state, last.startedAt + SETUP));
  if (!log.found.length) return undefined;
  const start = await get(`${WORKFLOW}/dispatches`, {
    method: "POST", headers: github(env),
    // after_intake: this round only delivers, it starts no paid intake.
    body: JSON.stringify({ ref: "main", inputs: { after_intake: "true" } }),
  });
  log.dispatch = start.status;
  if (start.ok) state.startedAt = now;
  return start.ok ? false : [401, 403, 404].includes(start.status) || undefined;
}

export async function tick(env, state, now) {
  const log = {};
  const alerts = [];

  const minute = new Date(now).getUTCMinutes() % 5;
  alerts.push(alarm(state, "pna", await pnaIsDown(), PNA_FAILS));

  // Without a key GitHub allows few questions an hour, so this one is asked every fifth minute.
  if (minute === 2) {
    const good = await runs(env, "status=success&per_page=1");
    log.success = good.list?.[0]?.updated_at ?? good.status ?? "no answer";
    alerts.push(alarm(state, "news",
      good.list ? now - (Date.parse(good.list[0]?.updated_at) || 0) > NEWS_SILENT : undefined));
  }

  const keyRefused = await speedUp(env, state, now, log).catch((error) => { log.speed = error.message; });
  alerts.push(alarm(state, "github", keyRefused, GITHUB_FAILS));

  if (env.ALERT_BOT_TOKEN) {
    await enroll(env, state).catch((error) => { log.enroll = error.message; });
    for (const alert of alerts.filter(Boolean)) {
      if (!state.chat) break;
      try {
        await telegram(env, "sendMessage", { chat_id: state.chat, text: alert.text });
        state.alarms[alert.name].on = alert.on; // only once it was really sent
      } catch (error) {
        log.alert = error.message;
      }
    }
  }
  return log;
}

export default {
  async scheduled(event, env) {
    const row = await env.DB.prepare("SELECT v FROM state WHERE k = 'state'").first();
    const state = { channels: [], channelsAt: 0, posts: {}, alarms: {}, ...(row ? JSON.parse(row.v) : {}) };
    const log = await tick(env, state, event.scheduledTime);
    state.log = { at: new Date(event.scheduledTime).toISOString(), ...log };
    console.log(JSON.stringify(state.log));
    await env.DB.prepare("INSERT INTO state(k, v) VALUES('state', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v")
      .bind(JSON.stringify(state)).run();
  },
};
