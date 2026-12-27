/** Optional, browser-only measurements from a recorded camera track. */
export type CameraMetrics = {
  frames: number;
  gaze_away: number | null;
  head_down: number | null;
  gesture_energy: number | null;
  posture_stability: number | null;
  upper_body_motion: number | null;
  face_detection_ratio: number;
  pose_detection_ratio: number;
  hand_detection_ratio: number;
};

type Point = { x: number; y: number; visibility?: number; presence?: number };
type Detection = {
  face?: Record<number, Point>;
  shoulders?: Point[];
  hands?: { points: Point[]; side?: { categoryName: string; score: number }; moving: boolean | null }[];
};
type Sample = Detection & { time: number };

const average = (values: number[]) => values.reduce((a, b) => a + b, 0) / values.length;
const visible = (point: Point | undefined): point is Point =>
  !!point && point.x >= 0 && point.x <= 1 && point.y >= 0 && point.y <= 1;
const distance = (a: Point, b: Point) => Math.hypot(a.x - b.x, a.y - b.y);

function eyeOffset(iris: Point, left: Point, right: Point, top: Point, bottom: Point) {
  if (![iris, left, right, top, bottom].every(visible)) return null;
  const width = distance(left, right);
  // Ignore closed eyes and degenerate landmark geometry.
  if (!width || distance(top, bottom) / width < 0.1) return null;
  const offset = ((iris.x - left.x) * (right.x - left.x) + (iris.y - left.y) * (right.y - left.y)) / (width * width);
  return offset >= 0 && offset <= 1 ? offset : null;
}

/** Same iris, nose and gesture definitions as backend/app/ml/vision.py.
 * Missing or low-coverage landmarks never turn into perfect or zero scores. */
export function measureCamera(samples: Sample[]): CameraMetrics | null {
  const frames = samples.length;
  if (frames < 5) return null;
  const gaze: number[] = [], head: number[] = [], movement: number[] = [];
  const stability: number[] = [], handMotion: number[] = [];
  let previousHands = new Map<string, Point[]>();
  let previousShoulders: Point[] | undefined;
  let lastTime = -Infinity;
  let faceFrames = 0, poseFrames = 0, handFrames = 0;
  for (const { face, shoulders, hands, time } of samples) {
    if (face && [face[1], face[33], face[263], face[152]].every(visible)) {
      faceFrames++;
      const left = eyeOffset(face[468], face[33], face[133], face[159], face[145]);
      const right = eyeOffset(face[473], face[362], face[263], face[386], face[374]);
      if (left !== null && right !== null) {
        gaze.push(Number(left < 0.32 || left > 0.68 || right < 0.32 || right > 0.68));
      }
      const eyes = (face[33].y + face[263].y) / 2;
      const chin = face[152].y - eyes;
      if (chin > 0 && face[1].y > eyes && face[1].y < face[152].y) {
        head.push(Number((face[1].y - eyes) / chin > 0.65));
      }
    }
    // Compare neighbors only inside the same 5 fps sample burst.
    const elapsed = time - lastTime;
    const adjacent = elapsed >= 0.1 && elapsed <= 0.3;
    lastTime = time;
    const shoulderSpan = shoulders?.length === 2 ? Math.abs(shoulders[0].x - shoulders[1].x) : 0;
    const belowFace = !face || ([face[1], face[33], face[263]].every(visible) &&
      shoulders?.every(p => p.y > face[1].y) && shoulderSpan > Math.abs(face[33].x - face[263].x));
    if (belowFace && shoulderSpan > 0 && shoulders?.every(p => visible(p) && p.visibility !== undefined &&
      p.visibility > 0.5 && (p.presence === undefined || p.presence > 0.5))) {
      poseFrames++;
      if (adjacent && previousShoulders) {
        const delta = (distance(shoulders[0], previousShoulders[0]) + distance(shoulders[1], previousShoulders[1])) / 2;
        const motion = delta * 0.2 / elapsed;
        movement.push(motion);
        // Fraction of intervals where shoulders shifted less than 5% of
        // their span, normalized for the speaker's distance to the camera.
        stability.push(Number(motion / distance(shoulders[0], shoulders[1]) < 0.05));
      }
      previousShoulders = shoulders;
    } else previousShoulders = undefined;

    const current = new Map<string, Point[]>();
    for (const { points, side, moving } of hands ?? []) {
      if (!side || !(side.score >= 0.6) || !side.categoryName || points.length !== 21 || !points.every(visible)) continue;
      if (current.has(side.categoryName)) continue;
      current.set(side.categoryName, points);
      const prior = previousHands.get(side.categoryName);
      if (adjacent && prior && moving != null) {
        const matched = moving ? points : prior;
        handMotion.push(average(matched.map((p, i) => distance(p, prior[i]))) * 0.2 / elapsed);
      }
    }
    if (current.size) handFrames++;
    previousHands = current;
  }
  const gaze_away = gaze.length / frames >= 0.5 ? average(gaze) : null;
  const head_down = head.length / frames >= 0.5 ? average(head) : null;
  const posture_stability = poseFrames / frames >= 0.5 && stability.length >= 3 ? average(stability) : null;
  const gesture_energy = handFrames / frames >= 0.2 && handMotion.length >= 3 ? Math.min(1, average(handMotion) * 20) : null;
  if ([gaze_away, head_down, gesture_energy, posture_stability].every(value => value === null)) return null;
  return {
    frames, gaze_away, head_down, gesture_energy, posture_stability,
    upper_body_motion: posture_stability === null ? null : average(movement),
    face_detection_ratio: faceFrames / frames,
    pose_detection_ratio: poseFrames / frames,
    hand_detection_ratio: handFrames / frames,
  };
}

// Bound CPU use on long takes while retaining 200ms intervals for motion.
export function sampleTimes(duration: number) {
  if (!Number.isFinite(duration) || duration <= 0) return [];
  const bursts = Math.min(12, Math.floor(duration / 0.8));
  return Array.from({ length: bursts * 4 }, (_, i) =>
    (Math.floor(i / 4) + 0.5) * duration / bursts + ((i % 4) - 1.5) * 0.2);
}

function waitFor(target: EventTarget, type: string, signal: AbortSignal) {
  return new Promise<Event>((resolve, reject) => {
    signal.throwIfAborted();
    function done(event: Event) {
      target.removeEventListener(type, done);
      target.removeEventListener("error", done);
      signal.removeEventListener("abort", done);
      if (event.type === type) resolve(event);
      else reject(new Error("Video analysis interrupted"));
    }
    target.addEventListener(type, done);
    target.addEventListener("error", done);
    signal.addEventListener("abort", done);
  });
}

async function seek(video: HTMLVideoElement, time: number, signal: AbortSignal) {
  signal.throwIfAborted();
  if (video.currentTime === time && video.readyState >= 2) return;
  video.currentTime = time;
  await waitFor(video, "seeked", signal);
}

async function readCamera(blob: Blob, signal: AbortSignal): Promise<CameraMetrics | null> {
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.preload = "auto";
  const url = URL.createObjectURL(blob);
  let worker: Worker | undefined;
  try {
    video.src = url;
    await waitFor(video, "loadedmetadata", signal);
    if (!video.videoWidth || !video.videoHeight) return null;
    // MediaRecorder WebM often omits duration. Seeking past EOF makes the
    // browser scan the local index before we plan samples.
    if (!Number.isFinite(video.duration)) await seek(video, Number.MAX_SAFE_INTEGER, signal);
    const times = sampleTimes(Number.isFinite(video.duration) ? video.duration : video.currentTime);
    if (times.length < 5) return null;
    worker = new Worker("/recorded-vision.worker.js");
    worker.postMessage("init");
    if (!(await waitFor(worker, "message", signal) as MessageEvent<boolean>).data) return null;
    const samples: Sample[] = [];
    const scale = Math.min(1, 768 / Math.max(video.videoWidth, video.videoHeight));
    for (const time of times) {
      await seek(video, time, signal);
      const frame = await createImageBitmap(video, {
        resizeWidth: Math.round(video.videoWidth * scale),
        resizeHeight: Math.round(video.videoHeight * scale),
      });
      if (signal.aborted) { frame.close(); return null; }
      worker.postMessage(frame, [frame]);
      const { data } = await waitFor(worker, "message", signal) as MessageEvent<Detection>;
      samples.push({ ...data, time: video.currentTime });
    }
    return measureCamera(samples);
  } finally {
    worker?.terminate();
    video.removeAttribute("src");
    video.load();
    URL.revokeObjectURL(url);
  }
}

export async function analyzeCamera(blob: Blob, signal: AbortSignal): Promise<CameraMetrics | null> {
  if (signal.aborted || !blob.size || typeof document === "undefined" || typeof Worker === "undefined" ||
    typeof OffscreenCanvas === "undefined" || typeof createImageBitmap === "undefined") return null;
  try {
    return await readCamera(blob, AbortSignal.any([signal, AbortSignal.timeout(60000)]));
  } catch {
    // An optional local fallback cannot fail or replace the server analysis.
    return null;
  }
}
