// Classic worker for MediaPipe's official IIFE / WebAssembly loader. Both
// models and runtime are served locally by the Next build. No frame is uploaded.
const assets = "/mediapipe-1.5.0";
const models = {};

async function initialize() {
  importScripts(assets + "/vision_bundle.js");
  const { FilesetResolver, FaceLandmarker, PoseLandmarker, HandLandmarker } = self.Vision;
  const runtime = await FilesetResolver.forVisionTasks(assets);
  const tasks = [
    ["face", FaceLandmarker, "face_landmarker", { minFaceDetectionConfidence: 0.6, minFacePresenceConfidence: 0.6 }],
    ["pose", PoseLandmarker, "pose_landmarker_lite", { minPoseDetectionConfidence: 0.6, minPosePresenceConfidence: 0.6 }],
    ["hand", HandLandmarker, "hand_landmarker", { numHands: 2, minHandDetectionConfidence: 0.6, minHandPresenceConfidence: 0.6 }],
  ];
  // Fetch concurrently, initialize sequentially because the WASM loader uses
  // shared globals. One unavailable detector must not hide the others.
  const buffers = await Promise.all(tasks.map(async ([, , name]) => {
    try {
      const response = await fetch(assets + "/" + name + ".task", { mode: "same-origin" });
      return response.ok ? new Uint8Array(await response.arrayBuffer()) : null;
    } catch {
      return null;
    }
  }));
  for (const [index, [key, Landmarker, , options]] of tasks.entries()) {
    if (!buffers[index]) continue;
    try {
      models[key] = await Landmarker.createFromOptions(runtime, {
        baseOptions: { modelAssetBuffer: buffers[index], delegate: "CPU" },
        // Samples include jumps across the recording. Do not interpolate between them.
        runningMode: "IMAGE",
        ...options,
      });
    } catch {
      continue;
    }
  }
  return Object.keys(models).length > 0;
}

function detect(name, frame) {
  try {
    return models[name]?.detect(frame);
  } catch {
    return undefined;
  }
}

// Compare landmark motion with a stationary prediction using the actual
// recorded pixels. Only one previous frame is retained inside this worker.
let context, previousPixels;
let previousHands = new Map();

function matchHand(before, after, prior, points) {
  if (!before || !after || !prior || prior.length !== points.length ||
      before.width !== after.width || before.height !== after.height) return null;
  const { width, height } = after;
  let fixed = 0, moved = 0, count = 0;
  for (let i = 0; i < points.length; i++) {
    const x = Math.floor(prior[i].x * width), y = Math.floor(prior[i].y * height);
    const u = Math.floor(points[i].x * width), v = Math.floor(points[i].y * height);
    if (Math.min(x, u) < 2 || Math.min(y, v) < 2 ||
        Math.max(x, u) >= width - 2 || Math.max(y, v) >= height - 2) continue;
    // Same 5x5 patches as the server, excluding the alpha channel.
    for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) {
      const a = ((y + dy) * width + x + dx) * 4;
      const b = ((v + dy) * width + u + dx) * 4;
      for (let c = 0; c < 3; c++) {
        fixed += Math.abs(before.data[a+c] - after.data[a+c]);
        moved += Math.abs(before.data[a+c] - after.data[b+c]);
      }
    }
    count++;
  }
  if (count * 2 < points.length) return null;
  return moved < fixed;
}

function trackedHands(frame, hand) {
  let pixels;
  if (hand?.landmarks.length) {
    const { width, height } = frame;
    try {
      if (!context || context.canvas.width !== width || context.canvas.height !== height) {
        context = new OffscreenCanvas(width, height).getContext("2d", { willReadFrequently: true });
      }
      context.drawImage(frame, 0, 0);
      pixels = context.getImageData(0, 0, width, height);
    } catch {
      // Pixel evidence is optional. Keep independent face and pose results.
    }
  }
  const current = new Map();
  const hands = (hand?.landmarks ?? []).map((points, i) => {
    const side = hand.handedness[i]?.[0];
    const name = side?.categoryName;
    const moving = matchHand(previousPixels, pixels, previousHands.get(name), points);
    if (name && !current.has(name)) current.set(name, points);
    return { points, side, moving };
  });
  previousHands = current;
  previousPixels = pixels;
  return hands;
}

self.onmessage = async ({ data }) => {
  if (data === "init") {
    try {
      self.postMessage(await initialize());
    } catch {
      self.postMessage(false);
    }
    return;
  }
  const frame = data;
  try {
    const face = detect("face", frame)?.faceLandmarks[0];
    const pose = detect("pose", frame)?.landmarks[0];
    const hand = detect("hand", frame);
    // Only return points used by the measurement code, never image data.
    self.postMessage({
      face: face && Object.fromEntries([1, 33, 133, 152, 159, 145, 263, 362, 386, 374, 468, 473].map(i => [i, face[i]])),
      shoulders: pose?.slice(11, 13),
      hands: trackedHands(frame, hand),
    });
  } finally {
    frame.close();
  }
};
