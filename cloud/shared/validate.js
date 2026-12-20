'use strict';

/**
 * Small shared validation helpers used by both @remotion-rattle/lambda and
 * @remotion-rattle/cloudrun control planes. Every helper throws a descriptive
 * Error (no silent coercion) so misconfigured renders fail fast.
 */

function assertNonEmptyString(name, value) {
  if (typeof value !== 'string' || value.trim().length === 0) {
    throw new Error(`${name} must be a non-empty string (got ${describe(value)})`);
  }
  return value;
}

function assertPositiveInt(name, value, { min = 1, max = Number.MAX_SAFE_INTEGER } = {}) {
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new Error(`${name} must be an integer between ${min} and ${max} (got ${describe(value)})`);
  }
  return value;
}

function assertOptionalPositiveInt(name, value, opts) {
  if (value === undefined || value === null) return undefined;
  return assertPositiveInt(name, value, opts);
}

function assertOneOf(name, value, allowed) {
  if (!allowed.includes(value)) {
    throw new Error(`${name} must be one of ${allowed.map((v) => JSON.stringify(v)).join(', ')} (got ${describe(value)})`);
  }
  return value;
}

function assertPlainObject(name, value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${name} must be an object (got ${describe(value)})`);
  }
  return value;
}

function assertOptionalObject(name, value) {
  if (value === undefined || value === null) return undefined;
  return assertPlainObject(name, value);
}

function assertNonNegativeNumber(name, value) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    throw new Error(`${name} must be a non-negative finite number (got ${describe(value)})`);
  }
  return value;
}

function describe(value) {
  if (typeof value === 'string') return JSON.stringify(value);
  if (value === undefined) return 'undefined';
  if (value === null) return 'null';
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) return `array(${value.length})`;
  return typeof value;
}

module.exports = {
  assertNonEmptyString,
  assertPositiveInt,
  assertOptionalPositiveInt,
  assertOneOf,
  assertPlainObject,
  assertOptionalObject,
  assertNonNegativeNumber,
  describe,
};
