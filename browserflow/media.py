"""Read-only media element state helpers.

These helpers are for validating playback behavior on sites and fixtures you
are authorized to test. They only inspect media state; they do not override a
page's media controls or simulate engagement.
"""

MEDIA_STATE_JS = r"""
(()=>{
  const out=[];
  const visit=(doc)=>{
    for(const m of doc.querySelectorAll('video,audio'))
      out.push({currentTime:m.currentTime,duration:m.duration,ended:m.ended,paused:m.paused,muted:m.muted,playbackRate:m.playbackRate});
    for(const f of doc.querySelectorAll('iframe')){
      try{if(f.contentDocument)visit(f.contentDocument)}catch(e){}
    }
  };
  visit(document);
  return out;
})()
"""
