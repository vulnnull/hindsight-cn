#!/usr/bin/env node
/**
 * Sessions API examples for Hindsight (Node.js): live sessions.
 * Run: node examples/api/sessions.mjs
 */
import { HindsightClient, sdk, createClient, createConfig } from '@vectorize-io/hindsight-client';

const HINDSIGHT_URL = process.env.HINDSIGHT_API_URL || 'http://localhost:8888';

// =============================================================================
// Setup (not shown in docs)
// =============================================================================
const client = new HindsightClient({ baseUrl: HINDSIGHT_URL });
const apiClient = createClient(createConfig({ baseUrl: HINDSIGHT_URL }));
const sessionId = `chat-${Math.random().toString(16).slice(2, 10)}`;

// =============================================================================
// Doc Examples
// =============================================================================

// [docs:sessions-append]
// Send the messages since the last append, in the OpenAI chat format your agent likely
// keeps already, each with your own id: sending one again (a retry after a lost response)
// stores nothing twice. The first append creates the session.
const { data: appended } = await sdk.appendSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: {
        session: { thoughts: true, document: true },
        messages: [
            { id: '1', role: 'user', content: 'Half cents round the wrong way.' },
            {
                id: '2',
                role: 'assistant',
                tool_calls: [{ id: 't1', type: 'function', function: { name: 'edit_file', arguments: '{"path": "pay/rounding.py"}' } }],
            },
            { id: '3', role: 'tool', tool_call_id: 't1', content: 'updated' },
        ],
    },
});
console.log(appended.thoughts, appended.checking);
// [/docs:sessions-append]

// [docs:sessions-thoughts]
// Thoughts come back with every append. `acked_thought` is the seq of the last thought you delivered:
// the response carries the thoughts after it, so a thought is handed over until you confirm it.
let delivered = 0;
const { data: polled } = await sdk.appendSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: { acked_thought: delivered },
});
for (const thought of polled.thoughts) {
    console.log(`#${thought.number} ${thought.text} (source: ${thought.source?.document_id ?? 'memory'})`);
    delivered = thought.seq;
}
// [/docs:sessions-thoughts]

// [docs:sessions-turn-end]
// The end of a turn saves the conversation into the session's document
// (`session:<id>` unless you named one), where memories are extracted from it.
await sdk.appendSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: {
        messages: [{ id: '4', role: 'assistant', content: 'Fixed: half cents round down.' }],
        turn_end: true,
        acked_thought: delivered,
    },
});
// [/docs:sessions-turn-end]

// [docs:sessions-get]
// One session: its counts, what the agent is working on, and every thought with what the agent
// said it did with it (used, already had it, all clear, or outdated).
const { data: s } = await sdk.getSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
});
console.log(s.request, s.files.map((f) => `${f.path} +${f.added} -${f.removed}`), s.outcomes, s.verdicts);
for (const thought of s.thoughts) {
    console.log(`#${thought.number} [${thought.trigger}] ${thought.text}`, thought.feedback?.verdict ?? '-');
}
// [/docs:sessions-get]

// [docs:sessions-turns]
// The turns in order, each typed by its role: what was said, the tools the assistant called,
// and each tool's output. Read on from the last seq + 1 while `more` is true.
const { data: page } = await sdk.listSessionTurns({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    query: { from_seq: 1, limit: 100 },
});
for (const turn of page.items) {
    const calls = turn.role === 'assistant' ? (turn.tool_calls ?? []).map((c) => c.function.name) : [];
    console.log(turn.seq, turn.role, turn.content, calls);
}

// Why each moment did or did not get a thought: the latest moments, and the steps behind each thought.
const { data: detail } = await sdk.getSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
});
for (const moment of detail.recent_moments) {
    console.log(moment.at, moment.trigger, moment.moment, moment.outcome);
}
for (const thought of detail.thoughts) {
    console.log(`#${thought.number} at ${thought.moment}`);
    for (const step of thought.trace?.steps ?? []) {
        console.log(`  ${step.kind} (${step.ms}ms): ${step.detail}`);
    }
}
// [/docs:sessions-turns]

// [docs:sessions-search]
// The turns of the bank's sessions whose words match, best first, with the words around each
// match. Filter by session, by time (`start_date` / `end_date`) and by role.
const { data: found } = await sdk.searchSessions({
    client: apiClient,
    path: { bank_id: 'my-bank' },
    query: { q: 'half cents rounding', role: 'user', limit: 25 },
});
for (const hit of found.hits) {
    console.log(hit.session_id, hit.seq, hit.role, hit.snippet);
}
// [/docs:sessions-search]

// [docs:sessions-update]
// Change a session's flags later: here, stop the thoughts and keep saving the conversation.
const { data: updated } = await sdk.updateSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: { thoughts: false },
});
console.log(updated.settings.document, updated.settings.thoughts, updated.settings.drop_saved_turns, updated.settings.index_tool_output);
// [/docs:sessions-update]

// [docs:sessions-list]
const { data: sessions } = await sdk.listSessions({
    client: apiClient,
    path: { bank_id: 'my-bank' },
    query: { limit: 20 },
});
for (const s of sessions.items) {
    console.log(s.session_id, s.last_event_at, s.thought_count);
}
// [/docs:sessions-list]


// [docs:sessions-delete]
// Deletes the session. The document it saved stays: that is memory now.
await sdk.deleteSession({ client: apiClient, path: { bank_id: 'my-bank', session_id: sessionId } });
// [/docs:sessions-delete]

// =============================================================================
// Cleanup (not shown in docs)
// =============================================================================
await client.deleteBank('my-bank');
