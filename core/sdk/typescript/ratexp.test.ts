// Run the shared SDK cases (../base/sdk_cases.json) against ratexp.ts.
//
//   node --experimental-strip-types --test core/sdk/typescript/ratexp.test.ts
//
// Each case talks to a fake core on a local port, so the SDK's real HTTP code runs.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "node:test";

import { RateXp, RateXpError } from "./ratexp.ts";

interface CoreAnswer {
  status: number;
  body: unknown;
}
interface RecordedRequest {
  method: string;
  path: string;
  body?: Record<string, unknown>;
}
interface Case {
  name: string;
  call: "get_evals" | "parse_eval_values" | "post_eval" | "post_trajectory";
  args: Record<string, unknown>;
  core_answers: CoreAnswer[];
  expected_requests: RecordedRequest[];
  expected_result?: unknown;
  expected_error?: { status: number };
}

const shared: { agent: string; cases: Case[] } = JSON.parse(
  readFileSync(new URL("../base/sdk_cases.json", import.meta.url), "utf-8"),
);

/** A core on a free local port that answers `answers` in order and records each request. */
async function fakeCore(answers: CoreAnswer[], requests: RecordedRequest[]): Promise<Server> {
  const pending = [...answers];
  const server = createServer((request, response) => {
    let body = "";
    request.on("data", (chunk) => (body += chunk));
    request.on("end", () => {
      const recorded: RecordedRequest = { method: request.method ?? "", path: request.url ?? "" };
      if (body) {
        recorded.body = JSON.parse(body);
      }
      requests.push(recorded);
      const answer = pending.shift()!;
      response.writeHead(answer.status, { "Content-Type": "application/json" });
      response.end(JSON.stringify(answer.body));
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return server;
}

function camelCase(name: string): string {
  return name.replace(/_(\w)/g, (_, letter: string) => letter.toUpperCase());
}

/** The case's call on the TypeScript API: the leading arguments by position, the rest as options. */
function callOf(rx: RateXp, testCase: Case): Promise<unknown> {
  const { reply, evals, eval_name, value, messages, ...rest } = testCase.args;
  const options = Object.fromEntries(
    Object.entries(rest).map(([name, given]) => [camelCase(name), given]),
  );
  if (testCase.call === "get_evals") {
    return rx.getEvals();
  }
  if (testCase.call === "parse_eval_values") {
    return rx.parseEvalValues(reply as string, evals as string[] | undefined);
  }
  if (testCase.call === "post_eval") {
    return rx.postEval(eval_name as string, value as boolean, options as never);
  }
  return rx.postTrajectory(messages as unknown[], {
    ...options,
    evalName: eval_name,
    value,
  } as never);
}

/** Take the request_id out of each /post-eval body, after checking that each is a new one;
 * return them in order. A /post-trajectory body keeps the request_id it was given. */
function takeOutPostEvalRequestIds(requests: RecordedRequest[]): unknown[] {
  const taken: unknown[] = [];
  for (const request of requests) {
    if (request.path === "/post-eval" && request.body) {
      const requestId = request.body.request_id;
      delete request.body.request_id;
      assert.ok(typeof requestId === "string" && requestId !== "");
      taken.push(requestId);
    }
  }
  assert.equal(new Set(taken).size, taken.length);
  return taken;
}

for (const testCase of shared.cases) {
  test(testCase.name, async () => {
    const requests: RecordedRequest[] = [];
    const server = await fakeCore(testCase.core_answers, requests);
    const { port } = server.address() as AddressInfo;
    let result: unknown = null;
    try {
      const rx = new RateXp({ agent: shared.agent, coreUrl: `http://127.0.0.1:${port}` });
      if (testCase.expected_error) {
        await assert.rejects(callOf(rx, testCase), (error: unknown) => {
          assert.ok(error instanceof RateXpError);
          assert.equal(error.status, testCase.expected_error!.status);
          return true;
        });
      } else {
        result = await callOf(rx, testCase);
      }
    } finally {
      server.close();
    }
    const requestIds = takeOutPostEvalRequestIds(requests);
    assert.deepEqual(requests, testCase.expected_requests);
    if (testCase.call === "post_eval") {
      assert.equal(result, requestIds[0]);
    } else if (!testCase.expected_error) {
      assert.deepEqual(result ?? null, testCase.expected_result);
    }
  });
}

test("no core answering rejects with a RateXpError with status 0", async () => {
  const server = createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise((resolve) => server.close(resolve)); // nothing listens on the port now
  const rx = new RateXp({ agent: "pr-review-agent", coreUrl: `http://127.0.0.1:${port}` });
  await assert.rejects(rx.getEvals(), (error: unknown) => {
    assert.ok(error instanceof RateXpError);
    assert.equal(error.status, 0);
    return true;
  });
});

test("the file holds the hosted core address once", () => {
  // npm ships this default; core puts its own address in its place for a download.
  const text = readFileSync(new URL("./ratexp.ts", import.meta.url), "utf-8");
  assert.equal(text.split('"https://ratexp-core.westeurope.cloudapp.azure.com"').length - 1, 1);
});

test("coreUrl wins over RATEXP_URL, which wins over the hosted core", () => {
  const saved = process.env.RATEXP_URL;
  try {
    delete process.env.RATEXP_URL;
    assert.equal(new RateXp({ agent: "bot" }).coreUrl, "https://ratexp-core.westeurope.cloudapp.azure.com");
    process.env.RATEXP_URL = "https://my-core.example/";
    assert.equal(new RateXp({ agent: "bot" }).coreUrl, "https://my-core.example");
    assert.equal(new RateXp({ agent: "bot", coreUrl: "http://127.0.0.1:9" }).coreUrl, "http://127.0.0.1:9");
  } finally {
    if (saved === undefined) {
      delete process.env.RATEXP_URL;
    } else {
      process.env.RATEXP_URL = saved;
    }
  }
});
