type IncidentStreamHandlers = {
  onOpen: () => Promise<void>;
  onFrame: (lines: string[]) => Promise<void>;
  onClose: () => void;
};

const maxFrameLength = 16_384;

export async function consumeIncidentStream(
  body: ReadableStream<Uint8Array>, signal: AbortSignal, handlers: IncidentStreamHandlers,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  let cancellation: Promise<void> | undefined;
  const cancel = () => cancellation ??= reader.cancel().catch(() => undefined);
  const abort = () => { void cancel(); };
  signal.addEventListener("abort", abort, { once: true });
  try {
    if (signal.aborted) return;
    await handlers.onOpen();
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done || signal.aborted) return;
      // A single browser chunk may contain many complete events. Bound each
      // decode before allocating a string, while preserving valid streams of any length.
      for (let offset = 0; offset < value.byteLength && !signal.aborted; offset += maxFrameLength) {
        pending += decoder.decode(value.subarray(offset, offset + maxFrameLength), { stream: true });
        let boundary = /\r?\n\r?\n/.exec(pending);
        while (boundary && !signal.aborted) {
          if (boundary.index > maxFrameLength) throw new Error("invalid event stream");
          const frame = pending.slice(0, boundary.index);
          pending = pending.slice(boundary.index + boundary[0].length);
          await handlers.onFrame(frame.split(/\r?\n/));
          boundary = /\r?\n\r?\n/.exec(pending);
        }
        // Up to three trailing characters may belong to a split CRLF delimiter.
        if (pending.length > maxFrameLength && pending.replace(/\r?\n\r?$|\r$/u, "").length > maxFrameLength) {
          throw new Error("invalid event stream");
        }
      }
    }
  } finally {
    signal.removeEventListener("abort", abort);
    try {
      if (!signal.aborted) handlers.onClose();
    } finally {
      // Release the HTTP stream even if snapshot, frame, or close handling failed.
      await cancel();
      reader.releaseLock();
    }
  }
}

const maxRetryDelayMs = 300_000;

function incidentRetryAfterMs(response: Response): number {
  if (response.status !== 429 && response.status !== 503) return 0;
  const value = response.headers.get("Retry-After")?.trim();
  if (!value) return 0;
  if (/^\d+$/u.test(value)) return Math.min(maxRetryDelayMs, Number(value) * 1000);
  const retryAt = Date.parse(value);
  if (!Number.isFinite(retryAt) || new Date(retryAt).toUTCString() !== value) return 0;
  return Math.min(maxRetryDelayMs, Math.max(0, retryAt - Date.now()));
}

export function createIncidentReconnect(signal: AbortSignal) {
  let retryAfterMs = 0;
  return {
    observe(response: Response) {
      retryAfterMs = Math.max(retryAfterMs, incidentRetryAfterMs(response));
    },
    wait(): Promise<void> {
      if (signal.aborted) return Promise.resolve();
      return new Promise(resolve => {
        const done = () => {
          clearTimeout(timer);
          signal.removeEventListener("abort", done);
          resolve();
        };
        // Jitter happens after the server's minimum, not inside it.
        const timer = setTimeout(done, Math.max(1500, retryAfterMs) + Math.floor(Math.random() * 1500));
        signal.addEventListener("abort", done, { once: true });
      });
    },
  };
}
