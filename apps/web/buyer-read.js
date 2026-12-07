export function canRetryRead(error) {
  return error.name==='TypeError' || error.name==='TimeoutError' ||
    [408,502,503,504].includes(error.status);
}

// Used only for reads. Each attempt has its own deadline and shares the view's cancellation.
export async function readWithRetry(read, signal, onRetry) {
  const attempt=()=>read(AbortSignal.any([signal,AbortSignal.timeout(8000)]));
  try { return await attempt(); }
  catch(error) {
    if(signal.aborted || !canRetryRead(error))throw error;
    onRetry();
    return attempt();
  }
}
