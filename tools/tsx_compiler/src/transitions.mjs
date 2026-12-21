import {playbackDuration} from './remotion_math.mjs';
import {shaderSetup} from '../shaders/webgl.mjs';

function duration(value, kind) {
  if (!Number.isInteger(value) || value<=0) {
    throw new Error('TransitionSeries.'+kind+' durationInFrames must be a positive integer');
  }
  return value;
}

function transition(props, fps) {
  const {timing, presentation, motionBlur} = props;
  if (typeof timing?.getProgress !== 'function' || typeof timing?.getDurationInFrames !== 'function') {
    throw new Error('TransitionSeries.Transition requires a timing object');
  }
  if (motionBlur) throw new Error('Tier A does not support TransitionSeries motionBlur');
  const length = duration(timing.getDurationInFrames({fps}), 'Transition');
  return {presentation, length, progress(frame) {
    const value = timing.getProgress({frame,fps});
    if (!Number.isFinite(value)) throw new Error('Transition timing returned invalid progress');
    return value;
  }};
}

// Resolve timing once per connector. The two sides use their own local
// clocks, including when an offset creates a gap or a third scene overlaps.
export function transitionTimeline(items, fps, parentEnd, plain = false) {
  const sequences = [];
  const overlays = [];
  let cursor = 0;
  for (const [i,item] of items.entries()) {
    const {kind,props} = item;
    const prev = items[i-1];
    if (kind !== 'seq' && prev && prev.kind !== 'seq') {
      throw new Error('TransitionSeries cannot have consecutive transitions or overlays');
    }
    if (kind === 'trans') item.transition = transition(props,fps);
  }
  for (const [i,item] of items.entries()) {
    const {kind,props} = item;
    if (kind === 'trans') continue;
    const offset = props.offset ?? 0;
    if (!Number.isInteger(offset)) throw new Error('TransitionSeries offset must be a finite integer');
    if (kind === 'overlay') {
      const half = duration(props.durationInFrames,'Overlay') / 2;
      const from = cursor - half + offset;
      if (from<0 || (sequences.length && half-offset>sequences.at(-1).length)) {
        throw new Error('TransitionSeries.Overlay extends beyond the previous sequence');
      }
      overlays.push({props, start:Math.round(from), after:half+offset});
      continue;
    }
    const enter = items[i-1]?.transition;
    const exit = items[i+1]?.transition;
    if (props.loop) throw new Error('TransitionSeries.Sequence does not accept loop. Nest a looping Sequence inside.');
    const rawStart = cursor+offset-(enter?.length ?? 0);
    const start = plain ? rawStart : Math.max(0,rawStart);
    const rate = props.playbackRate ?? 1;
    if (typeof rate !== 'function' && !(Number.isFinite(rate) && rate>0)) throw new Error('Invalid playbackRate');
    const len = props.durationInFrames;
    if (!(Number.isFinite(len) && len>0) && !(len===Infinity && i===items.length-1)) {
      throw new Error('Series.Sequence needs a positive durationInFrames. Only the last can have Infinity.');
    }
    const window = () => plain ? Math.max(0,parentEnd()-start) : parentEnd()+Math.max(0,-rawStart);
    const output = playbackDuration(rate,len,window);
    // A Series clip can start before zero. Its playback may remain unbounded
    // even though the next sibling's start needs a finite timeline cursor.
    const length = plain || Number.isFinite(output) ? output : parentEnd()+1;
    if (length < (enter?.length ?? 0) || length < (exit?.length ?? 0)) {
      throw new Error('TransitionSeries.Sequence is shorter than the transition duration');
    }
    if (items[i-1]?.kind === 'overlay' && overlays.at(-1).after>length) {
      throw new Error('TransitionSeries.Overlay extends beyond the next sequence');
    }
    sequences.push({props,start,length,enter,exit});
    cursor = Number.isFinite(length) ? start+length : parentEnd()+1;
  }
  return {sequences,overlays};
}

function slide(direction, progress, entering) {
  // Match the small seam overlap in the upstream slide presentation.
  const corrected = progress === 1 ? 1 : progress - 0.0001;
  const start = entering ? progress - 1 : corrected;
  const end = entering ? 1 - corrected : -progress;
  switch (direction) {
    case 'from-left': return `translateX(${start*100}%)`;
    case 'from-right': return `translateX(${end*100}%)`;
    case 'from-top': return `translateY(${start*100}%)`;
    case 'from-bottom': return `translateY(${end*100}%)`;
    default: throw new Error('Unknown slide direction '+direction);
  }
}

// Wrap each side separately, nesting entering inside exiting for middle
// sequences. A presentation can itself be a user-authored TSX component.
function present(runtime, tr, side, progress, children, both) {
  const h = runtime.React.createElement;
  const fill = runtime.Remotion.AbsoluteFill;
  const entering = side === 'entering';
  const context = runtime.transitionContexts[side];
  const content = h(context.Provider, {value:progress}, children);
  const presentation = tr.presentation ?? {kind:'slide'};
  const options = presentation.props ?? {};
  if (presentation.shader) {
    if (presentation.unavailable) throw new Error(presentation.kind+' requires CPU WebGL2. '+shaderSetup);
    if (options.effects?.length || options.effectsOutputSize!=null) {
      throw new Error('Tier A does not support custom transition effect chains');
    }
    // Evaluate each side in its own sequence context before pairing layers.
    return h(fill,null,content);
  }
  if (presentation.component) {
    return h(presentation.component,{
      presentationDirection:side, presentationProgress:progress, presentationDurationInFrames:tr.length,
      passedProps:options, bothEnteringAndExiting:both,
    },content);
  }
  if (presentation.approximatedWith) runtime.warn('TransitionSeries: ' + presentation.approximatedWith);
  const overrides = entering ? options.enterStyle : options.exitStyle;
  const direction = options.direction ?? 'from-left';
  const center = {justifyContent:'center',alignItems:'center'};
  switch (presentation.kind) {
    case 'none': return h(fill,{style:overrides},content);
    case 'fade': {
      const opacity = entering ? progress : options.shouldFadeOutExitingScene ? 1-progress : 1;
      return h(fill,{style:{opacity,...overrides}},content);
    }
    case 'slide': {
      const transform = slide(direction,progress,entering);
      return h(fill,{style:{...center,transform,...overrides}},content);
    }
    case 'cube':
    case 'flip': {
      if (presentation.unavailable) throw new Error('cube requires npm ci --prefix tools/tsx_compiler/preview');
      if (!['from-left','from-right','from-top','from-bottom'].includes(direction)) {
        throw new Error('Unknown '+presentation.kind+' direction '+direction);
      }
      const flip = presentation.kind==='flip';
      const outer = flip ? (entering ? options.outerEnterStyle : options.outerExitStyle) : undefined;
      const inner = flip ? (entering ? options.innerEnterStyle : options.innerExitStyle) : undefined;
      // The React presenter spreads inner styles after its own rotation.
      // A user-provided transform replaces that rotation, including culling.
      if (inner && Object.hasOwn(inner,'transform')) {
        return h(fill,{style:outer},h(fill,{style:inner},content));
      }
      const raw = outer?.perspective ?? options.perspective ?? 1000;
      const px = typeof raw==='string' && /^\s*[+]?(?:\d+\.?\d*|\.\d+)px\s*$/i.test(raw);
      const perspective = px ? parseFloat(raw) : raw;
      if (perspective!=='none' && !Number.isFinite(perspective)) throw new Error('Perspective must be a finite number of pixels');
      const face = {kind:presentation.kind,direction,entering,progress,
        perspective:perspective==='none' ? Infinity : Math.max(1,perspective),
        showBack:(inner?.backfaceVisibility ?? inner?.WebkitBackfaceVisibility)==='visible'};
      const style = {position:'absolute',top:0,left:0,width:'100%',height:'100%',
        display:'flex',flexDirection:'column',...inner};
      return h(fill,{style:outer},h('rattle-plane',{face,style},content));
    }
    case 'pushCut': {
      const {cutProgress:cut=5/11,outgoingScale=1.04,incomingStartScale=1.04,
        incomingEndScale=1.07,transformOrigin='50% 50%',flashColor='#f5f2ed',
        flashOpacity=0.2,flashFrames=2} = options;
      const clamp = n=>Math.max(0,Math.min(1,n));
      // Accelerate into the cut and ease out from the incoming zoom. Keep
      // the concealed scene mounted so its frame, audio and hooks still run.
      const remaining = clamp((1-progress)/(1-cut));
      const scale = entering
        ? incomingEndScale+(incomingStartScale-incomingEndScale)*remaining**2
        : 1+(outgoingScale-1)*clamp(progress/cut)**2;
      const sinceCut = (progress-cut)*tr.length;
      // Remotion 4.0.551 keeps the outgoing artwork under transparent pixels
      // for the overlap. flashFrames is the incoming tail only. Set
      // flashOpacity to zero to also suppress the one-frame lead-in.
      const flash = flashOpacity*(entering
        ? (flashFrames===0 ? 0 : clamp(1-sinceCut/flashFrames))
        : clamp(1+sinceCut));
      const outer = entering ? options.outerEnterStyle : options.outerExitStyle;
      const inner = entering ? options.innerEnterStyle : options.innerExitStyle;
      return h(fill,{style:{opacity:entering && progress<cut ? 0 : 1,overflow:'hidden',...outer}},
        h(fill,{style:{transform:'scale('+scale+')',transformOrigin,...inner}},content),
        flash>0 ? h(fill,{style:{backgroundColor:flashColor,opacity:flash}}) : null);
    }
    case 'iris':
    case 'clockWipe': {
      const {width,height} = options;
      if (!(Number.isFinite(width) && width>0 && Number.isFinite(height) && height>0)) {
        throw new Error(presentation.kind+' requires positive finite width and height');
      }
      // The previous scene remains visible through any transparent parts of
      // the new one. Only the incoming scene receives the circular clip.
      if (!entering) return h(fill,{style:options.outerExitStyle},
        h(fill,{style:options.innerExitStyle},content));
      const style = {position:'absolute',top:0,left:0,width:'100%',height:'100%',
        display:'flex',flexDirection:'column',...options.innerEnterStyle};
      const radial = {kind:presentation.kind,progress,width,height};
      return h(fill,{style:options.outerEnterStyle},h('rattle-wipe',{style,radial},content));
    }
    case 'wipe': {
      const outer = entering ? options.outerEnterStyle : options.outerExitStyle;
      const inner = entering ? options.innerEnterStyle : options.innerExitStyle;
      return h(fill,{style:outer},h('rattle-wipe',{
        style:{position:'absolute',top:0,left:0,width:'100%',height:'100%',display:'flex',
          flexDirection:'column',...center,...inner},
        direction,progress,entering,
      },content));
    }
    default: throw new Error('Unsupported transition presentation');
  }
}

export function transitionChildren(runtime, seq, frame) {
  const {props,enter,exit,start,length} = seq;
  let children = props.children;
  const enterProgress = enter?.progress(frame-start);
  if (enter) children = present(runtime,enter,'entering',enterProgress,children,!!exit);
  if (exit) children = present(runtime,exit,'exiting',exit.progress(frame-start-length+exit.length),children,!!enter);
  return {children,enterProgress};
}

// Intersect the unit square with either side of one moving edge. Drawing
// complementary regions keeps transparent areas transparent on both sides.
export function wipePolygon({direction, progress, entering}) {
  const toward = {
    'from-left': [1,0], 'from-right': [-1,0],
    'from-top': [0,1], 'from-bottom': [0,-1],
    'from-top-left': [1,1], 'from-top-right': [-1,1],
    'from-bottom-left': [1,-1], 'from-bottom-right': [-1,-1],
  }[direction];
  if (!Array.isArray(toward)) throw new Error('Unknown wipe direction '+direction);
  const [dx,dy] = toward;
  const p = Math.max(0,Math.min(1,progress));
  const square = [[0,0],[1,0],[1,1],[0,1]];
  if (p===0 || p===1) return (p===1) === entering ? square : [];
  const edge = (Math.abs(dx)+Math.abs(dy))*p + Math.min(0,dx) + Math.min(0,dy);
  const distance = ([x,y]) => (x*dx+y*dy-edge) * (entering ? 1 : -1);
  const points = [];
  for (const [i,a] of square.entries()) {
    const b = square[(i+1)%4];
    const da = distance(a), db = distance(b);
    if (da<=0) points.push(a);
    if (da*db<0) {
      const t = da/(da-db);
      points.push([a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t]);
    }
  }
  return points;
}
