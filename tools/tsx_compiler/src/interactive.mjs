// Render the timing and layout of editable layers. In rendering mode the
// upstream components bypass Studio's controls and overrides.
const tags = [
  'A','Article','Aside','Button','Circle','Code','Div','Ellipse','Em','Footer',
  'G','H1','H2','H3','H4','H5','H6','Header','Label','Li','Line','Main','Nav',
  'Ol','P','Path','Pre','Rect','Section','Small','Span','Strong','Svg','Text','Ul',
];

export function croppedStyle(style,top=0,right=0,bottom=0,left=0) {
  const values=[top,right,bottom,left];
  if (!values.every(n=>typeof n==='number' && Number.isFinite(n))) throw new TypeError('Crop values must be finite numbers');
  if (values.some(n=>n>100)) throw new RangeError('Crop values are fractions from 0 to 1');
  if (!values.some(n=>n>0)) return style;
  const crop=values.map(n=>Math.max(0,Math.min(1,n)));
  for (const i of [0,1]) if (crop[i]+crop[i+2]>1) crop[i]=crop[i+2]=0.5;
  return {...style,clipPath:'inset('+crop.map(n=>100*n+'%').join(' ')+')'};
}

// The timeline consumes these props before it renders the user component.
// Dimensions and style stay on a layout="none" child, including SVG tags.
export function timedLayer(h,Sequence,Component,layout='none') {
  if (layout!=='none' && layout!=='absolute-fill') throw new Error('Invalid Interactive layout: '+layout);
  return function TimedLayer(props) {
    const {from,durationInFrames,trimBefore,playbackRate,loop,loopBehavior,freeze,hidden,
      controls,name,showInTimeline,premountFor,postmountFor,styleWhilePremounted,styleWhilePostmounted,
      _remotionInternalStack,cropLeft,cropRight,cropTop,cropBottom,style,...rest}=props;
    const timing={from,durationInFrames,trimBefore,playbackRate,loop,loopBehavior,freeze,hidden,layout};
    const display=croppedStyle(style,cropTop,cropRight,cropBottom,cropLeft);
    if (layout==='absolute-fill') {
      const {width,height,...child}=rest;
      return h(Sequence,{...timing,width,height,style:{overflow:'hidden',...display}},h(Component,child));
    }
    const element=h(Component,{...rest,style:display});
    return h(Sequence,timing,element);
  };
}

export function createInteractive(h,Sequence,upstream) {
  const api={};
  for (const [name,value] of Object.entries(upstream)) {
    if (name.endsWith('Schema') && name!=='withSchema') api[name]=value;
  }
  api._internalMakeRemotionComponentIdentity=upstream._internalMakeRemotionComponentIdentity;
  for (const name of tags) {
    const Layer=timedLayer(h,Sequence,name.toLowerCase());
    Layer.displayName='Interactive.'+name;
    api[name]=Layer;
  }
  api.withSchema=({Component,componentName,layout,wrapInSequence})=>{
    if (!Component) throw new Error('Interactive requires a Component');
    const Layer=wrapInSequence
      ? timedLayer(h,Sequence,Component,layout)
      : ({_remotionInternalStack,...props})=>h(Component,{...props,controls:null});
    Layer.displayName=componentName || Component.displayName || Component.name || 'Component';
    return Layer;
  };
  api.create=options=>api.withSchema({...options,wrapInSequence:true});
  return api;
}
