import { afterEach, expect, it } from "vitest";
import { startStubModel, type StubModel } from "./stub-model";

let stub: StubModel | undefined;
afterEach(async () => {
  await stub?.close();
  stub = undefined;
});

const localUrl = (s: StubModel): string =>
  s.containerUrl.replace("host.docker.internal", "127.0.0.1");

// #7660: an empty or non-JSON body used to throw (`"input" in ""`), an unhandled rejection that
// failed the whole e2e run even when the harness test passed.
it.each(["", "not json", "42", "[1,2]", "null"])(
  "answers a %j body instead of throwing",
  async (body) => {
    stub = await startStubModel();
    const res = await fetch(`${localUrl(stub)}/v1/chat/completions`, {
      method: "POST",
      body,
      signal: AbortSignal.timeout(5_000),
    });
    expect(res.status).toBe(200);
    const reply = (await res.json()) as { object: string };
    expect(reply.object).toBe("chat.completion");
    expect(stub.requests()).toBe(1);
  }
);

it("still echoes a normal chat-completions body", async () => {
  stub = await startStubModel();
  const res = await fetch(`${localUrl(stub)}/v1/chat/completions`, {
    method: "POST",
    body: JSON.stringify({ model: "x", messages: [{ role: "user", content: "marker-123" }] }),
  });
  const reply = (await res.json()) as { choices: { message: { content: string } }[] };
  expect(reply.choices[0].message.content).toContain("marker-123");
});
