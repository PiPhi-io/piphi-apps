import type { FastifyInstance } from "fastify";
import { dispatchAutomationActionFromFastify } from "piphi-runtime-kit-node/adapters/fastify";

import { parentToken } from "../authorization.js";
import { commands } from "../contract.js";
import { automations, commandNodeId, executeDriverCommand } from "../state.js";

const valueSelectors = [
  "endpoint", "endpoint_id", "endpointId", "value", "value_id", "valueId",
  "command_class", "commandClass", "property", "property_key", "propertyKey",
];

function targetId(sources: Record<string, unknown>[], names: string[], fallback: string): string {
  const values = sources.flatMap((source) => names.filter((name) => name in source).map((name) => source[name]));
  if (values.some((value) => typeof value !== "string" || !value.trim() || value !== values[0])) {
    throw Object.assign(new Error("invalid_or_conflicting_id"), { statusCode: 400 });
  }
  return values.length ? String(values[0]) : fallback;
}

export function registerCommandRoutes(app: FastifyInstance): void {
  app.post("/command", async (request, reply) => {
    const body = (request.body ?? {}) as {
      contract_version?: string;
      command?: string;
      capability_id?: string;
      capability?: string;
      capability_requirements?: string[];
      config_id?: string;
      device_id?: string;
      entity_id?: string;
      target?: Record<string, unknown>;
      params?: Record<string, unknown>;
      args?: Record<string, unknown>;
      idempotency_key?: string;
      idempotencyKey?: string;
    };
    if ((body.command !== undefined && typeof body.command !== "string") ||
        (body.capability_id !== undefined && typeof body.capability_id !== "string") ||
        (body.command !== undefined && body.capability_id !== undefined && body.command !== body.capability_id)) {
      return reply.code(400).send({ ok: false, error: "invalid_or_conflicting_command", retryable: false });
    }
    const commandName = (body.command ?? body.capability_id ?? "").trim();
    if (!commandName) {
      return reply.code(400).send({ ok: false, reason: "Missing command" });
    }
    const internalSetValue = commandName === "set_value";
    if (!Object.hasOwn(commands, commandName) && !internalSetValue) {
      return reply.code(400).send({ ok: false, reason: `Unsupported command: ${commandName}` });
    }

    if (body.target !== undefined && (!body.target || typeof body.target !== "object" || Array.isArray(body.target))) {
      return reply.code(400).send({ ok: false, error: "invalid_target" });
    }
    const target = body.target ?? {};
    if (valueSelectors.some((key) => Object.hasOwn(body, key) || Object.hasOwn(target, key))) {
      return reply.code(400).send({ ok: false, error: "ambiguous_command_selector", retryable: false });
    }
    const deviceId = targetId([body, target], ["device_id", "deviceId"], "zwave-js-service");
    const configId = targetId([body, target], ["config_id", "configId"], deviceId);
    targetId([body, target], ["entity_id", "entityId"], "");
    const args = body.params ?? body.args ?? {};
    if (commandName !== "refresh_controller_information" && commandName !== "reconnect_driver") {
      const node = commandNodeId(args);
      for (const source of [body, target] as Record<string, unknown>[]) {
        if (("node_id" in source || "nodeId" in source) && commandNodeId(source) !== node) {
          return reply.code(400).send({ ok: false, error: "invalid_or_conflicting_id" });
        }
      }
    }
    if (internalSetValue) {
      const key = request.headers["x-piphi-idempotency-key"];
      if (typeof key !== "string" || !/^[\x21-\x2b\x2d-\x7e]{1,200}$/.test(key) ||
          key === parentToken() || key === process.env.PIPHI_INTEGRATION_INTERNAL_TOKEN?.trim() ||
          [body.idempotency_key, body.idempotencyKey].some((value) => value !== undefined && value !== key)) {
        return reply.code(400).send({ ok: false, error: "idempotency_key_required", retryable: false });
      }
      if (body.args !== undefined && body.params !== undefined) {
        return reply.code(400).send({ ok: false, error: "ambiguous_write_intent", retryable: false });
      }
      const result = await executeDriverCommand(configId, "set_value", args, { key, deviceId });
      return reply.code(result.ok ? 200 : result.outcome === "rejected" ? 422 : 409).send(result);
    }
    const requestedCapabilities = [
      body.capability,
      ...(Array.isArray(body.capability_requirements) ? body.capability_requirements : []),
    ].filter((value): value is string => Boolean(value));
    const unsupportedCapability = requestedCapabilities.find((capability) => capability !== `action.${commandName}`);
    if (unsupportedCapability) {
      return reply.code(400).send({
        ok: false,
        error: "unsupported_capability",
        message: `This runtime does not support capability ${unsupportedCapability}`,
      });
    }
    const result = await dispatchAutomationActionFromFastify(automations, request, {
      ...body,
      command: commandName,
      args: body.params ?? body.args ?? {},
      deviceId,
      configId,
      target,
    });
    return reply.code(result.ok ? 200 : 422).send({
      ...result.toJSON(),
      ...(result.ok ? result.result : {}),
    });
  });
}
