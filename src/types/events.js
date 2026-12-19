/**
 * DevPilot Event Contract (JSDoc reference matching backend/app/models.py)
 *
 * @typedef {"shogun" | "samurai" | "sentinel" | "shadow" | "orchestrator"} AgentType
 *
 * @typedef {Object} BaseEvent
 * @property {number} id
 * @property {string} ts
 * @property {AgentType} agent
 * @property {string} type
 * @property {Record<string, any>} data
 *
 * Supported event types:
 * - mission_started
 * - plan_created
 * - tool_called
 * - tool_result
 * - test_failed
 * - test_passed
 * - retry
 * - review_finding
 * - finding_resolved
 * - clarification_requested
 * - approval_requested
 * - approval_granted
 * - approval_rejected
 * - mission_done
 * - mission_escalated
 * - budget_update
 */

export {};
