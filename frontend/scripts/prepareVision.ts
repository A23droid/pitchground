// Serve the pinned npm runtime and the same Google models as the SageMaker
// image from our own origin. No recordings are sent to a model provider.
import { createHash } from "node:crypto";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
import { basename, dirname, join } from "node:path";

const models = [
  ["face_landmarker", "face_landmarker", "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"],
  ["pose_landmarker", "pose_landmarker_lite", "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a"],
  ["hand_landmarker", "hand_landmarker", "fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1"],
];

export async function prepareVision(root: string) {
  const source = dirname(require.resolve("@mediapipe/tasks-vision"));
  const destination = join(root, "public", "mediapipe-1.5.0");
  await mkdir(destination, { recursive: true });
  for (const path of ["vision_bundle.js", "wasm/vision_wasm_internal.js", "wasm/vision_wasm_internal.wasm", "LICENSE", "NOTICE"]) {
    await copyFile(join(source, path), join(destination, basename(path)));
  }
  await Promise.all(models.map(([group, name, expected]) => prepareModel(root, destination, group, name, expected)));
}

async function prepareModel(root: string, destination: string, group: string, name: string, expected: string) {
  const target = join(destination, name + ".task");
  const valid = (data: Uint8Array) => createHash("sha256").update(data).digest("hex") === expected;
  // A local developer with existing verified assets can build offline.
  const local = [target, join(root, "..", "backend", "models", group + ".task")];
  for (const path of local) {
    const cached = await readFile(path).catch(() => null);
    if (cached && valid(cached)) {
      if (path !== target) await writeFile(target, cached);
      return;
    }
  }
  const url = "https://storage.googleapis.com/mediapipe-models/" + group + "/" + name + "/float16/1/" + name + ".task";
  const response = await fetch(url, { signal: AbortSignal.timeout(60000) });
  if (!response.ok) throw new Error("Could not download " + name + " (HTTP " + response.status + ")");
  const data = new Uint8Array(await response.arrayBuffer());
  if (!valid(data)) throw new Error("Unexpected MediaPipe model checksum for " + name);
  await writeFile(target, data);
}
