export type ResponseMedia = { audioBlob: Blob; videoBlob: Blob | null };
export type ResponseRecorder = { stop: () => void; dispose: () => void };

export async function openResponseStream(cancelled: () => boolean): Promise<MediaStream> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("Microphone recording requires a supported browser on HTTPS or localhost.");
  }
  try {
    return await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
  } catch {
    // Don't trigger a second permission prompt after the user leaves the page.
    if (cancelled()) throw new DOMException("Recording cancelled", "AbortError");
    try {
      return await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      throw new Error("Allow microphone access in your browser, then try again.");
    }
  }
}

// One audio file for transcription, one silent video for vision. At six minutes
// these targets leave room for encoder variation under the upload limits.
const formats = {
  audio: ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"],
  video: ["video/webm;codecs=vp8", "video/webm;codecs=vp9", "video/webm", "video/mp4"],
};

function createRecorder(track: MediaStreamTrack, kind: "audio" | "video") {
  const mimeType = formats[kind].find((type) => MediaRecorder.isTypeSupported?.(type));
  const bitrate = kind === "audio" ? { audioBitsPerSecond: 96_000 } : { videoBitsPerSecond: 900_000 };
  const stream = new MediaStream([track]);
  try {
    return new MediaRecorder(stream, { ...bitrate, mimeType });
  } catch {
    return new MediaRecorder(stream, bitrate);
  }
}

export function recordResponse(
  stream: MediaStream,
  onReady: (media: ResponseMedia) => void,
  onError: (message: string) => void,
): ResponseRecorder {
  const audio = stream.getAudioTracks().find((track) => track.readyState === "live");
  const video = stream.getVideoTracks().find((track) => track.readyState === "live");
  if (!audio) throw new Error("Microphone unavailable. Allow access and try again.");
  if (typeof MediaRecorder === "undefined") throw new Error("This browser cannot record media. Try a current browser.");
  const recorders = [createRecorder(audio, "audio")];
  if (video) recorders.push(createRecorder(video, "video"));
  const blobs: Blob[] = [];
  let stopping = false;
  let closed = false;

  function dispose() {
    closed = true;
    for (const recorder of recorders) {
      recorder.onerror = recorder.onstop = recorder.ondataavailable = null;
      if (recorder.state !== "inactive") recorder.stop();
    }
  }
  function fail() {
    if (closed) return;
    dispose();
    onError("Recording was interrupted or empty. Check your microphone and camera, then try again.");
  }
  try {
    recorders.forEach((recorder, index) => {
      const chunks: Blob[] = [];
      recorder.ondataavailable = ({ data }) => {
        if (data.size) chunks.push(data);
      };
      recorder.onerror = fail;
      recorder.onstop = () => {
        if (closed) return;
        if (!stopping || !chunks.length) return fail();
        blobs[index] = new Blob(chunks, { type: recorder.mimeType || chunks[0].type });
        if (blobs[0] && (!video || blobs[1])) {
          dispose();
          onReady({ audioBlob: blobs[0], videoBlob: blobs[1] ?? null });
        }
      };
      recorder.start(250);
    });
  } catch (error) {
    dispose();
    throw error;
  }
  return {
    dispose,
    stop() {
      if (stopping || closed) return;
      stopping = true;
      try {
        for (const recorder of recorders) recorder.stop();
      } catch {
        fail();
      }
    },
  };
}
