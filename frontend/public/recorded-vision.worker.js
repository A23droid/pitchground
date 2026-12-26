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
      hands: hand?.landmarks.map((points, i) => ({ points, side: hand.handedness[i]?.[0] })),
    });
  } finally {
    frame.close();
  }
};
