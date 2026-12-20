// Zod v3 validation helpers + a compact Zod -> JSON Schema converter for
// composition `propsSchema` (exported to Studio / SDK consumers).
//
// Supports the Zod v3 `_def.typeName` internals for the types used in Remotion
// prop schemas: object, string, number, boolean, enum, nativeEnum, literal,
// array, union, optional, nullable, default, catch, effects (refine/transform),
// record, tuple, any/unknown/never, intersection.

export function formatZodIssues(error) {
  const issues = (error && (error.issues || error.errors)) || [];
  if (!issues.length) return String(error && error.message ? error.message : error);
  return issues
    .map((iss) => {
      const path = Array.isArray(iss.path) && iss.path.length ? iss.path.join('.') : '(root)';
      const code = iss.code ? ` [${iss.code}]` : '';
      return `${path}: ${iss.message}${code}`;
    })
    .join('; ');
}

function typeName(schema) {
  return schema && schema._def && schema._def.typeName ? schema._def.typeName : null;
}

function applyChecksString(json, checks) {
  for (const c of checks || []) {
    if (!c || !c.kind) continue;
    switch (c.kind) {
      case 'min':
        json.minLength = c.value;
        break;
      case 'max':
        json.maxLength = c.value;
        break;
      case 'length':
        json.minLength = c.value;
        json.maxLength = c.value;
        break;
      case 'email':
        json.format = 'email';
        break;
      case 'url':
        json.format = 'uri';
        break;
      case 'uuid':
        json.format = 'uuid';
        break;
      case 'datetime':
        json.format = 'date-time';
        break;
      case 'regex':
        if (c.regex) json.pattern = c.regex.source;
        break;
      default:
        break;
    }
  }
  return json;
}

function applyChecksNumber(json, checks) {
  for (const c of checks || []) {
    if (!c || !c.kind) continue;
    switch (c.kind) {
      case 'int':
        json.type = 'integer';
        break;
      case 'min':
        json.minimum = c.value;
        if (c.inclusive === false) json.exclusiveMinimum = c.value;
        break;
      case 'max':
        json.maximum = c.value;
        if (c.inclusive === false) json.exclusiveMaximum = c.value;
        break;
      case 'multipleOf':
        json.multipleOf = c.value;
        break;
      default:
        break;
    }
  }
  return json;
}

export function zodToJsonSchema(schema) {
  try {
    return convert(schema);
  } catch {
    return {};
  }
}

function convert(schema) {
  if (!schema || !schema._def) return {};
  const def = schema._def;
  const tn = def.typeName;
  switch (tn) {
    case 'ZodObject': {
      const shape = typeof schema.shape === 'function' ? schema.shape() : typeof def.shape === 'function' ? def.shape() : def.shape || {};
      const properties = {};
      const required = [];
      for (const key of Object.keys(shape || {})) {
        const propSchema = shape[key];
        properties[key] = convert(propSchema);
        const ptn = typeName(propSchema);
        if (!(ptn === 'ZodOptional' || ptn === 'ZodDefault' || ptn === 'ZodCatch')) required.push(key);
      }
      const out = { type: 'object', properties, additionalProperties: false };
      if (required.length) out.required = required;
      return out;
    }
    case 'ZodString': {
      return applyChecksString({ type: 'string' }, def.checks);
    }
    case 'ZodNumber': {
      return applyChecksNumber({ type: 'number' }, def.checks);
    }
    case 'ZodBigInt':
      return { type: 'integer' };
    case 'ZodBoolean':
      return { type: 'boolean' };
    case 'ZodDate':
      return { type: 'string', format: 'date-time' };
    case 'ZodNull':
      return { type: 'null' };
    case 'ZodUndefined':
      return {};
    case 'ZodAny':
    case 'ZodUnknown':
      return {};
    case 'ZodNever':
      return { not: {} };
    case 'ZodLiteral': {
      const val = def.value;
      const out = { const: val };
      if (typeof val === 'string') out.type = 'string';
      else if (typeof val === 'number') out.type = 'number';
      else if (typeof val === 'boolean') out.type = 'boolean';
      return out;
    }
    case 'ZodEnum':
      return { type: 'string', enum: Array.isArray(def.values) ? def.values.slice() : [] };
    case 'ZodNativeEnum': {
      const raw = def.values || {};
      const values = [];
      for (const k of Object.keys(raw)) {
        const v = raw[k];
        const isReverseKey = typeof raw[v] === 'number' || (typeof v === 'number' && raw[v] === k);
        if (typeof v === 'number') continue; // skip reverse mapping of numeric enums
        if (!values.includes(v)) values.push(v);
        if (isReverseKey) continue;
      }
      const allStrings = values.every((v) => typeof v === 'string');
      const out = { enum: values };
      if (allStrings) out.type = 'string';
      return out;
    }
    case 'ZodArray': {
      const out = { type: 'array', items: convert(def.type) };
      for (const c of def.checks || []) {
        if (c.kind === 'min') out.minItems = c.value;
        if (c.kind === 'max') out.maxItems = c.value;
        if (c.kind === 'length') {
          out.minItems = c.value;
          out.maxItems = c.value;
        }
      }
      return out;
    }
    case 'ZodTuple':
      return { type: 'array', items: Array.isArray(def.items) ? def.items.map(convert) : convert(def.items) };
    case 'ZodRecord':
      return { type: 'object', additionalProperties: def.valueType ? convert(def.valueType) : {} };
    case 'ZodUnion': {
      const opts = (def.options || []).map(convert);
      if (opts.length === 1) return opts[0];
      return { anyOf: opts };
    }
    case 'ZodDiscriminatedUnion': {
      const opts = (def.options || []).map(convert);
      return { anyOf: opts };
    }
    case 'ZodIntersection': {
      return { allOf: [convert(def.left), convert(def.right)] };
    }
    case 'ZodOptional': {
      return convert(def.innerType);
    }
    case 'ZodNullable': {
      const inner = convert(def.innerType);
      return { ...inner, nullable: true };
    }
    case 'ZodDefault': {
      const inner = convert(def.innerType);
      if (typeof def.defaultValue === 'function') {
        try {
          inner.default = def.defaultValue();
        } catch {
          /* ignore */
        }
      }
      return inner;
    }
    case 'ZodCatch': {
      const inner = convert(def.innerType);
      return inner;
    }
    case 'ZodEffects': {
      const innerSchema = def.schema;
      const inner = convert(innerSchema);
      if (schema.__rattleColor || (innerSchema && innerSchema.__rattleColor)) {
        inner.format = 'color';
      }
      return inner;
    }
    case 'ZodBranded':
      return convert(def.type);
    case 'ZodReadonly':
      return convert(def.innerType);
    case 'ZodLazy':
      return {};
    case 'ZodPipeline':
      return convert(def.out || def.in);
    case 'ZodPromise':
      return convert(def.type);
    case 'ZodFunction':
      return {};
    case 'ZodMap':
    case 'ZodSet':
      return { type: 'array' };
    case 'ZodNaN':
      return { type: 'number' };
    default:
      return {};
  }
}
