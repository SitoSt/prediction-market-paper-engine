// Feature detection only: the scene itself creates its own renderer.
let cached: boolean | null = null;

export function resetWebGLCache(): void {
  cached = null;
}

function probe(create: () => HTMLCanvasElement): boolean {
  let gl: unknown = null;
  try {
    const canvas = create();
    gl = canvas.getContext("webgl2") ?? canvas.getContext("webgl");
    return gl != null;
  } catch {
    return false;
  } finally {
    // Release the probe context so it does not count against the browser's context limit.
    try {
      (gl as WebGLRenderingContext | null)?.getExtension?.("WEBGL_lose_context")?.loseContext();
    } catch {
      // Nothing to release.
    }
  }
}

// The default probe is cached; an injected canvas factory (tests) never is.
export function hasWebGL(create?: () => HTMLCanvasElement): boolean {
  if (create) return probe(create);
  cached ??= probe(() => document.createElement("canvas"));
  return cached;
}
