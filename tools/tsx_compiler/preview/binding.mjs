// Resolve native bindings from the optional preview package. Importing the
// compiler must still work when only the core TSX dependencies are installed.
import {createRequire} from 'node:module';
const localRequire = createRequire(import.meta.url);
let binding;

export function canvasBinding() {
  try {
    return binding ??= localRequire('@napi-rs/canvas');
  } catch (error) {
    throw new Error('Install the optional preview dependencies with npm ci --prefix tools/tsx_compiler/preview', {cause:error});
  }
}

export function canvasAvailable() {
  try {
    return Boolean(canvasBinding());
  } catch {
    return false;
  }
}
