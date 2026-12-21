import {test} from 'node:test';
import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';
import {createSession} from '../src/compiler.mjs';
import {createPainter} from './paint.mjs';
import {previewDefaults} from './render.mjs';

// Exercise the actual host fonts and canvas alongside the normal tests of
// vector text. The compiler and preview must consume the same frame object.
for (const file of ['../fixtures/Root.tsx','../fixtures_p2_extra/RootExtra.tsx',
  '../../../examples/flagship/ChromiumKillerShowcase.tsx','../fixtures/Signal.tsx','../fixtures/Aperture.tsx']) {
  test('render start, midpoint and end of '+file,async t=>{
    const session = createSession(fileURLToPath(new URL(file,import.meta.url)),previewDefaults());
    const comps = await session.resolveCompositions({});
    assert.ok(comps.length);
    let count = 0;
    for (const comp of comps) {
      const paint = createPainter(comp.width,comp.height);
      for (const frame of new Set([0,Math.floor(comp.durationInFrames/2),comp.durationInFrames-1])) {
        const ir = await session.renderSceneIRAsync(frame,comp);
        const label = comp.id+' at '+frame;
        assert.doesNotMatch(session.irToRscene(ir),/NaN|Infinity|undefined/,label);
        assert.equal(paint(ir).data().length,comp.width*comp.height*4,label);
        count++;
      }
    }
    t.diagnostic(comps.length+' compositions, '+count+' frames');
  });
}
