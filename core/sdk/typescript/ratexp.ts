/**
 * RateXp SDK: qualify your agent with human evals, asked where the run happened.
 *
 * Install it with npm, or put @ratexp/ratexp in package.json:
 *
 *     npm install @ratexp/ratexp
 *
 * Or download this one file from your RateXp core, with the address of that core inside:
 *
 *     curl -fsSL https://ratexp-core.azurewebsites.net/get-typescript-sdk -o ratexp.ts
 *
 * At the end of a run, your agent asks its own question where the person is (the chat, the
 * pull request, the Jira ticket), built from the evals of core. The person answers any of the
 * evals in their own words. Then your agent reads the eval values out of the reply, posts each
 * one, and posts the run's messages when the person allowed it:
 *
 *     import { RateXp } from "@ratexp/ratexp"; // or "./ratexp" for the downloaded file
 *
 *     const rx = new RateXp({ agent: "pr-review-agent" });
 *     const { evals } = await rx.getEvals();
 *     await postComment(evals.map((e) => `${e.question} ${e.good_label} / ${e.bad_label}`).join("\n"));
 *     // ... the person replies, for example "satisfied yes, great review"
 *     for (const [evalName, value] of Object.entries(await rx.parseEvalValues(replyText))) {
 *       const requestId = await rx.postEval(evalName, value, { sessionId: "pr-42", comment: replyText });
 *       if (personAllowedSharing) {
 *         await rx.postTrajectory(messages, { sessionId: "pr-42", requestId, evalName, value, comment: replyText });
 *       }
 *     }
 *
 * The SDK talks to the hosted core, or to the core in the RATEXP_URL environment variable, or
 * to the coreUrl you give RateXp. Node.js 20 or later (or any runtime with fetch), no
 * dependencies. The guide: https://ratexp-core.azurewebsites.net/guide/docs/sdk/
 */

// The core to talk to when neither coreUrl nor RATEXP_URL names one: the hosted core. A
// download from a core holds that core's address here instead.
export const CORE_URL: string = "https://ratexp-core.azurewebsites.net";

/** One eval of core: its question, and the label and meaning of each answer. */
export interface Eval {
  name: string;
  question: string;
  good_label: string;
  good_description: string;
  bad_label: string;
  bad_description: string;
}

/** The evals of core, and the one it asks when nobody names an eval. */
export interface EvalList {
  default_eval: string;
  evals: Eval[];
}

/** RateXp core did not take a request. status is core's HTTP status, or 0 when core did not answer. */
export class RateXpError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(`RateXp core answered ${status}: ${detail}`);
    this.name = "RateXpError";
    this.status = status;
    this.detail = detail;
  }
}

/** The run that a rating is about. */
export interface RunOptions {
  sessionId: string;
  skillName?: string;
}

/** Calls core's API for one agent, named by `agent` on the dashboard. Each call has the name of its core endpoint. */
export class RateXp {
  readonly agent: string;
  readonly coreUrl: string;
  readonly timeoutMs: number;

  constructor(options: { agent: string; coreUrl?: string; timeoutMs?: number }) {
    this.agent = options.agent;
    this.coreUrl = (options.coreUrl || environmentCoreUrl() || CORE_URL).replace(/\/+$/, "");
    this.timeoutMs = options.timeoutMs ?? 30_000;
  }

  /** The evals of core, each with its question and the label and meaning of each answer. One HTTP call. */
  async getEvals(): Promise<EvalList> {
    return this.call("GET", "/get-evals");
  }

  /**
   * The eval values in the person's reply: each answered eval, true for its good answer and
   * false for its bad one; empty when the reply answers no eval. `evals` names the evals your
   * question offered; none means every eval of core. core stores nothing. One HTTP call.
   */
  async parseEvalValues(reply: string, evals?: string[]): Promise<Record<string, boolean>> {
    const body: Record<string, unknown> = { reply };
    if (evals?.length) {
      body.evals = evals;
    }
    const answer = await this.call("POST", "/parse-eval-values", body);
    return answer.eval_values;
  }

  /**
   * Store the person's answer to one eval: true for its good answer, false for its bad one.
   * Resolves to the new request ID of the rating; give it to postTrajectory. One HTTP call.
   */
  async postEval(
    evalName: string,
    value: boolean,
    options: RunOptions & { comment?: string },
  ): Promise<string> {
    const requestId = crypto.randomUUID();
    await this.call("POST", "/post-eval", {
      ...this.runFields(options),
      request_id: requestId,
      ...rated(evalName, value, options.comment ?? null),
    });
    return requestId;
  }

  /**
   * Store your agent's messages for the rating that postEval resolved `requestId` for; give
   * the same evalName, value and comment, which core labels the messages with. Call it only
   * when the person allowed it. One HTTP call.
   */
  async postTrajectory(
    messages: unknown[],
    options: RunOptions & { requestId: string; evalName: string; value: boolean; comment?: string },
  ): Promise<void> {
    await this.call("POST", "/post-trajectory", {
      ...this.runFields(options),
      request_id: options.requestId,
      ...rated(options.evalName, options.value, options.comment ?? null),
      messages,
    });
  }

  private runFields(options: RunOptions): Record<string, string> {
    const fields: Record<string, string> = { agent: this.agent, session_id: options.sessionId };
    if (options.skillName) {
      fields.skill_name = options.skillName;
    }
    return fields;
  }

  // The answer's shape depends on the endpoint, so the callers above read it field by field.
  private async call(method: string, path: string, body?: object): Promise<any> {
    let response: Response;
    try {
      response = await fetch(this.coreUrl + path, {
        method,
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (error) {
      // No connection, or no answer in time.
      throw new RateXpError(0, String(error));
    }
    if (!response.ok) {
      throw new RateXpError(response.status, await response.text());
    }
    return response.json();
  }
}

// The messages carry the rating too: core labels them with it.
function rated(evalName: string, value: boolean, comment: string | null) {
  return { eval_name: evalName, score: value ? 1 : 2, comment };
}

// RATEXP_URL where the runtime has environment variables (Node.js, Deno, Bun); none in a browser.
function environmentCoreUrl(): string | undefined {
  const runtime = globalThis as { process?: { env?: Record<string, string | undefined> } };
  return runtime.process?.env?.RATEXP_URL;
}
