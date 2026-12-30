import { fetchEventSource } from '@microsoft/fetch-event-source';

// Safari before 17.4 has AbortController but lacks AbortSignal.any.
async function withCancellation(scope, signal, run) {
  if (!signal || scope.aborted) return run(scope);
  if (signal.aborted) return run(signal);
  if (typeof AbortSignal.any === 'function') return run(AbortSignal.any([scope, signal]));

  const controller = new AbortController();
  const abort = event => controller.abort(event.target.reason);
  scope.addEventListener('abort', abort, { once: true });
  signal.addEventListener('abort', abort, { once: true });
  try {
    return await run(controller.signal);
  } finally {
    scope.removeEventListener('abort', abort);
    signal.removeEventListener('abort', abort);
  }
}

export function createScopedStorage(namespace, storage = window.localStorage) {
  if (!namespace) throw new Error('A workspace storage namespace is required.');
  return {
    getItem: key => storage.getItem(`${namespace}:${key}`),
    setItem: (key, value) => storage.setItem(`${namespace}:${key}`, value),
    removeItem: key => storage.removeItem(`${namespace}:${key}`),
  };
}

export function createBrowserTransport({ baseUrl = '', headers = () => ({}), resourceUrl = path => path } = {}) {
  let scope = new AbortController();
  const address = path => `${baseUrl}${path}`;
  async function send(url, options) {
    const merged = new Headers(await headers());
    new Headers(options.headers).forEach((value, name) => merged.set(name, value));
    return fetch(url, { ...options, headers: merged, credentials: 'same-origin' });
  }
  function request(path, options = {}, consume = response => response) {
    // For streams the request lifetime ends when the reader finishes, not when headers arrive.
    return withCancellation(scope.signal, options.signal, async signal => {
      const response = await send(address(path), { ...options, signal });
      return consume(response);
    });
  }
  function subscribe(path) {
    const controller = new AbortController();
    const listeners = new Map();
    const connection = {
      readyState: 0,
      onerror: null,
      addEventListener(name, callback) {
        if (!listeners.has(name)) listeners.set(name, new Set());
        listeners.get(name).add(callback);
      },
      close() { connection.readyState = 2; controller.abort(); },
    };
    const lifetime = scope.signal;
    withCancellation(lifetime, controller.signal, signal => fetchEventSource(address(path), {
      fetch: send,
      signal,
      openWhenHidden: true,
      async onopen(response) {
        if (!response.ok || !response.headers.get('content-type')?.includes('text/event-stream')) {
          connection.readyState = 2;
          throw new Error(`Progress stream rejected: ${response.status}`);
        }
        connection.readyState = 1;
      },
      onmessage(message) {
        for (const callback of listeners.get(message.event || 'message') ?? []) {
          callback({ data: message.data, lastEventId: message.id });
        }
      },
      onclose() {
        if (!controller.signal.aborted) {
          connection.readyState = 2;
          connection.onerror?.(new Error('Progress stream closed before a terminal event.'));
        }
      },
      onerror(error) {
        if (signal.aborted) throw error;
        connection.onerror?.(error);
        if (connection.readyState === 2) throw error;
        connection.readyState = 0;
      },
    })).catch(error => {
      if (!controller.signal.aborted && !lifetime.aborted) connection.onerror?.(error);
    });
    return connection;
  }
  return { fetch: request, subscribe, CLOSED: 2, resourceUrl: path => resourceUrl(address(path)), dispose: () => {scope.abort(); scope = new AbortController();} };
}
