import React, { useEffect, useRef } from 'react';

export function RecordingWave({ capture }) {
  const waveform = useRef(null);
  useEffect(() => {
    const preference = window.matchMedia?.('(prefers-reduced-motion: reduce)');
    let stop;
    function observe() {
      stop?.();
      if (preference?.matches) return;
      const bars = waveform.current.children;
      stop = capture?.observe?.(levels => {
        for (let i = 0; i < bars.length; i++) bars[i].style.setProperty('--mic-level', levels[i]);
      });
    }
    observe();
    preference?.addEventListener?.('change', observe);
    return () => { preference?.removeEventListener?.('change', observe); stop?.(); };
  }, [capture]);

  return <span className="recording-wave" ref={waveform} aria-hidden="true">
    {Array.from({ length: 9 }, (_, index) => <i key={index}/>)}
  </span>;
}

export function RecognitionDots() {
  return <span className="recognition-dots" aria-hidden="true"><i/><i/><i/></span>;
}
