"""Mix live inbound WebRTC tracks; optionally stream chunks to the host disk."""
WEBRTC_RECORDER = r"""
(() => {
  window.__meetingAudioTracks = [];
  const PeerConnection = window.RTCPeerConnection;
  if (!PeerConnection) return;
  const audio = new AudioContext();
  const destination = audio.createMediaStreamDestination();
  const sources = new Map();
  function add(track) {
    if (track.kind !== 'audio' || sources.has(track.id)) return;
    window.__meetingAudioTracks.push(track);
    const source = audio.createMediaStreamSource(new MediaStream([track]));
    source.connect(destination);
    sources.set(track.id, source);
    track.addEventListener('ended', () => { source.disconnect(); sources.delete(track.id); });
  }
  window.RTCPeerConnection = new Proxy(PeerConnection, {
    construct(target, args) {
      const connection = new target(...args);
      connection.addEventListener('track', event => add(event.track));
      return connection;
    }
  });
  async function encode(blob) {
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let binary = '';
    for (let offset=0; offset<bytes.length; offset+=32768) {
      binary += String.fromCharCode(...bytes.subarray(offset,offset+32768));
    }
    return btoa(binary);
  }
  window.__meetingRecorder = {
    async start() {
      await audio.resume();
      this.parts = [];
      this.pending = Promise.resolve();
      this.recorder = new MediaRecorder(destination.stream, {mimeType:'audio/webm;codecs=opus'});
      this.recorder.ondataavailable = event => {
        if (!event.data.size) return;
        if (window.__meetingAudioChunk) {
          this.pending = this.pending.then(async () => window.__meetingAudioChunk(await encode(event.data)));
        } else this.parts.push(event.data);
      };
      this.recorder.start(2000);
      return sources.size;
    },
    stop() {
      return new Promise((resolve,reject) => {
        this.recorder.onstop = async () => {
          try {
            await this.pending;
            resolve(window.__meetingAudioChunk ? '' : await encode(new Blob(this.parts)));
          } catch(error) {reject(error);}
        };
        this.recorder.stop();
      });
    }
  };
})();
"""
