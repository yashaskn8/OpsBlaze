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
      pending += decoder.decode(value, { stream: true });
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
