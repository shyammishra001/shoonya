<!DOCTYPE html>
<html lang="en">
<head><style data-metaai-safe-area>:root { scroll-padding-top: var(--safe-area-scroll-padding-top, 0px); }
[data-safe-area-inset-root]::before {
  background: inherit;
  content: "";
  height: var(--safe-area-inset-top, 0px);
  inset: 0 0 auto;
  pointer-events: none;
  position: fixed;
  z-index: 2147483647;
}
</style><script data-metaai-safe-area-runtime>// (c) Meta Platforms, Inc. and affiliates. Confidential and proprietary.

(() => {
  const params = new URLSearchParams(window.location.search);
  const rawInset = params.get('top_inset_px');
  const parsedInset = rawInset !== null && /^\d+$/.test(rawInset)
    ? Number(rawInset)
    : 0;
  const topInset = params.get('has_top_banner') === '1'
    ? Math.min(parsedInset, 256)
    : 0;
  document.documentElement.style.setProperty('--safe-area-inset-top', `${topInset}px`);
  document.documentElement.style.setProperty('--safe-area-scroll-padding-top', `${topInset}px`);

  function observeNavigation() {
    const root = document.getElementById('root');
    if (root === null) return;
    const observed = new Set();
    let scheduled = false;

    function syncScrollPadding() {
      const elements = new Set(root.querySelectorAll('[data-safe-area-sticky-top]'));
      for (const element of observed) {
        if (!elements.has(element)) {
          resizeObserver.unobserve(element);
          observed.delete(element);
        }
      }
      for (const element of elements) {
        if (!observed.has(element)) {
          resizeObserver.observe(element);
          observed.add(element);
        }
      }
      let padding = topInset;
      for (const element of elements) {
        const style = window.getComputedStyle(element);
        if (style.position !== 'sticky' && style.position !== 'fixed') continue;
        const top = Number.parseFloat(style.top);
        if (Number.isFinite(top)) {
          padding = Math.max(padding, top + element.getBoundingClientRect().height);
        }
      }
      document.documentElement.style.setProperty(
        '--safe-area-scroll-padding-top', `${Math.ceil(padding)}px`,
      );
    }

    function scheduleUpdate() {
      if (scheduled) return;
      scheduled = true;
      queueMicrotask(() => {
        scheduled = false;
        syncScrollPadding();
      });
    }

    const resizeObserver = new ResizeObserver(scheduleUpdate);
    const mutationObserver = new MutationObserver(scheduleUpdate);
    mutationObserver.observe(root, {
      attributeFilter: ['class', 'data-safe-area-sticky-top', 'hidden', 'style'],
      attributes: true,
      childList: true,
      subtree: true,
    });
    window.addEventListener('resize', scheduleUpdate);
    scheduleUpdate();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', observeNavigation, {once: true});
  } else {
    observeNavigation();
  }
})();
</script><script data-metaai-records-guard>// (c) Meta Platforms, Inc. and affiliates. Confidential and proprietary.

// When the records API rejects a write because the app is at its record
// limit, this page answers the next writes itself with the same rejection.
// The answers come after a delay, under an exponential backoff, and one probe
// write goes to the network per backoff window. A new record that the API
// accepts, or a delete that removes a record, ends the backoff. The backoff
// also ends when a write comes 60 s or more after the last window, and no probe
// from the last 60 s is in flight. The state is in memory only.
//
// The compiled-HTML contract checks (`stateful_crud_contract.rs` and
// `stateful_hosted_release.rs`) read this file as part of the app. So it must
// not contain a quoted records action, a browser storage API, the JSON request
// header or encoder, a quoted POST method, a collection argument, or a name
// bound to a quoted word. It must also not call a network function with a
// quoted URL.
(() => {
  const nativeFetch = window.fetch;
  if (typeof nativeFetch !== 'function') return;
  const NativeRequest = window.Request;
  const NativeResponse = window.Response;
  const NativeURL = window.URL;
  const NativePromise = window.Promise;
  const parseJson = JSON.parse;
  const reflectApply = Reflect.apply;
  const startTimer = window.setTimeout.bind(window);
  const stopTimer = window.clearTimeout.bind(window);
  const monotonicNow = window.performance.now.bind(window.performance);

  const CAPACITY_STATUS = 409;
  const CAPACITY_BODY = '{"error":"artifact record limit reached"}';
  const FIRST_WINDOW_MS = 1000;
  const MAX_WINDOW_MS = 60000;
  const LOCAL_ANSWER_DELAY_MS = 500;
  const MAX_TRACKED_RECORDS = 2048;
  const actionName = operation => ['records', operation].join('.');
  const CREATE = actionName('create');
  const PUT = actionName('put');
  const GET = actionName('get');
  const LIST = actionName('list');
  const DELETE = actionName('delete');
  const OBSERVED_ACTIONS = [CREATE, PUT, GET, LIST, DELETE];
  const POST_METHOD = ['PO', 'ST'].join('');
  const LOCAL_HEADERS = [
    [['content', 'type'].join('-'), ['application', 'json'].join('/') + '; charset=utf-8'],
    ['cache-control', 'no-store'],
    ['x-metaai-records-guard', 'capacity'],
  ];

  // `epoch` changes when a window opens or closes. A rejected or accepted write
  // that was sent in an earlier epoch does not change the window, so the writes
  // that were in flight when the limit was reached count as one rejection.
  let streak = 0;
  let windowEndsAt = 0;
  let epoch = 0;
  let activeProbe = null;
  const knownIds = new Set();
  const knownKeys = new Map();

  function recordKey(collection, value) {
    return `${collection}\n${value}`;
  }

  function rememberId(collection, id) {
    if (typeof id !== 'string') return;
    const key = recordKey(collection, id);
    knownIds.delete(key);
    knownIds.add(key);
    if (knownIds.size > MAX_TRACKED_RECORDS) knownIds.delete(knownIds.values().next().value);
  }

  // `savedId` is null when the outcome of the write is unknown. Then the key
  // keeps the id that an earlier answer saved.
  function rememberIdempotencyKey(collection, idempotencyKey, savedId) {
    if (typeof idempotencyKey !== 'string') return;
    const key = recordKey(collection, idempotencyKey);
    const id = savedId ?? knownKeys.get(key) ?? null;
    knownKeys.delete(key);
    knownKeys.set(key, id);
    if (knownKeys.size > MAX_TRACKED_RECORDS) knownKeys.delete(knownKeys.keys().next().value);
  }

  function forgetRecord(savedId) {
    knownIds.delete(savedId);
    for (const [idempotencyKey, keySavedId] of knownKeys) {
      if (keySavedId === savedId) knownKeys.delete(idempotencyKey);
    }
  }

  function forgetId(collection, id) {
    if (typeof id === 'string') forgetRecord(recordKey(collection, id));
  }

  function targetsActions(input, init) {
    const isRequest = input instanceof NativeRequest;
    const method = init?.method ?? (isRequest ? input.method : 'GET');
    if (String(method).toUpperCase() !== POST_METHOD) return false;
    const base = window.location.href;
    const url = isRequest ? input.url : String(input);
    return new NativeURL(url, base).href === new NativeURL('actions', base).href;
  }

  // Returns the body text, a promise of it for a Request body, or null when
  // the body cannot be JSON text.
  function requestBody(input, init) {
    const body = init?.body;
    if (body !== undefined && body !== null) return typeof body === 'string' ? body : null;
    return input instanceof NativeRequest ? input.clone().text() : null;
  }

  function requestSignal(input, init) {
    if (init !== undefined && init !== null && init.signal !== undefined) return init.signal;
    return input instanceof NativeRequest ? input.signal : null;
  }

  function parseAction(text) {
    let payload;
    try {
      payload = parseJson(text);
    } catch {
      return null;
    }
    if (payload === null || typeof payload !== 'object' || Array.isArray(payload)) return null;
    const name = payload.action;
    if (!OBSERVED_ACTIONS.includes(name)) return null;
    const args = payload.args ?? {};
    if (typeof args !== 'object' || Array.isArray(args)) return null;
    const collection = args.collection ?? 'items';
    if (typeof collection !== 'string') return null;
    return {name, args, collection};
  }

  function isWrite(action) {
    return action.name === CREATE || action.name === PUT;
  }

  // The records API accepts these writes at the limit when their record
  // exists: a create that replays a known idempotency key, and a put to a known
  // record. A key or id is known when this page saw its record saved, or sent
  // it in a write whose outcome is unknown.
  function mayStillSucceed(action) {
    if (action.name === CREATE) {
      const idempotencyKey = action.args.idempotency_key;
      return typeof idempotencyKey === 'string'
        && knownKeys.has(recordKey(action.collection, idempotencyKey));
    }
    const id = action.args.id;
    return typeof id === 'string' && knownIds.has(recordKey(action.collection, id));
  }

  function rememberUnknownOutcome(action) {
    if (action.name === CREATE) {
      rememberIdempotencyKey(action.collection, action.args.idempotency_key, null);
    } else {
      rememberId(action.collection, action.args.id);
    }
  }

  // The API rejects a known key or id for capacity only when its record does
  // not exist.
  function revokeExemption(action) {
    if (action.name === PUT) {
      forgetId(action.collection, action.args.id);
      return;
    }
    const key = recordKey(action.collection, action.args.idempotency_key);
    const savedId = knownKeys.get(key);
    knownKeys.delete(key);
    if (typeof savedId === 'string') forgetRecord(savedId);
  }

  // A probe that never settles stops holding writes back after the longest
  // window.
  function windowIsOpen(time) {
    if (time < windowEndsAt) return true;
    return activeProbe !== null && time - activeProbe.startedAt < MAX_WINDOW_MS;
  }

  function openWindow(sentEpoch) {
    if (sentEpoch !== epoch) return;
    streak += 1;
    windowEndsAt = monotonicNow() + Math.min(MAX_WINDOW_MS, FIRST_WINDOW_MS * 2 ** (streak - 1));
    epoch += 1;
  }

  function closeWindow() {
    if (streak === 0) return;
    streak = 0;
    windowEndsAt = 0;
    activeProbe = null;
    epoch += 1;
  }

  // The delay keeps an awaited retry loop from running on every microtask.
  function answerLocally(signal) {
    return new NativePromise((resolve, reject) => {
      if (signal?.aborted) {
        reject(signal.reason);
        return;
      }
      let timer = 0;
      const abort = () => {
        stopTimer(timer);
        reject(signal.reason);
      };
      timer = startTimer(() => {
        signal?.removeEventListener('abort', abort);
        resolve(new NativeResponse(CAPACITY_BODY, {status: CAPACITY_STATUS, headers: LOCAL_HEADERS}));
      }, LOCAL_ANSWER_DELAY_MS);
      signal?.addEventListener('abort', abort, {once: true});
    });
  }

  function responseData(text) {
    try {
      const payload = parseJson(text);
      return payload !== null && typeof payload === 'object' ? payload.data : undefined;
    } catch {
      return undefined;
    }
  }

  function track(action, data) {
    const collection = action.collection;
    switch (action.name) {
      case LIST:
        if (Array.isArray(data?.records)) {
          for (const record of data.records) rememberId(collection, record?.id);
        }
        return;
      case DELETE:
        if (data === true) {
          forgetId(collection, action.args.id);
          closeWindow();
        }
        return;
      case CREATE:
        if (typeof data?.id === 'string') {
          rememberIdempotencyKey(collection, action.args.idempotency_key, recordKey(collection, data.id));
        }
        rememberId(collection, data?.id);
        return;
      default:
        rememberId(collection, data?.id);
    }
  }

  async function observe(action, response, sent) {
    try {
      const status = response.status;
      const succeeded = status >= 200 && status < 300;
      // A write that the API accepts only below the limit proves free space.
      if (succeeded && isWrite(action) && !sent.mayStillSucceed && sent.epoch === epoch) {
        closeWindow();
      }
      const capacityCandidate = status === CAPACITY_STATUS && isWrite(action);
      if (!succeeded && !capacityCandidate) return;
      const text = await response.clone().text();
      if (succeeded) {
        track(action, responseData(text));
      } else if (text === CAPACITY_BODY) {
        if (sent.mayStillSucceed) revokeExemption(action);
        openWindow(sent.epoch);
      }
    } finally {
      if (sent.probe !== null && activeProbe === sent.probe) activeProbe = null;
    }
  }

  function handle(action, send, signal) {
    if (action === null) return send();
    const sent = {epoch, mayStillSucceed: false, probe: null};
    if (isWrite(action)) {
      sent.mayStillSucceed = mayStillSucceed(action);
      if (streak > 0 && !sent.mayStillSucceed) {
        const time = monotonicNow();
        if (windowIsOpen(time)) return answerLocally(signal);
        if (time - windowEndsAt < MAX_WINDOW_MS) {
          activeProbe = {startedAt: time};
          sent.probe = activeProbe;
        } else {
          // Another client or the agent can free space where this page cannot
          // see it. So after a quiet period the write goes out as a normal write.
          closeWindow();
          sent.epoch = epoch;
        }
      }
    }
    return send().then(
      response => observe(action, response, sent).then(() => response, () => response),
      error => {
        if (sent.probe !== null && activeProbe === sent.probe) activeProbe = null;
        // A write that fails or is aborted after it is sent can still save its
        // record.
        if (isWrite(action)) rememberUnknownOutcome(action);
        throw error;
      },
    );
  }

  function guardedFetch(input, init) {
    const self = this;
    const args = arguments;
    const send = () => reflectApply(nativeFetch, self, args);
    let body;
    let signal;
    try {
      if (!targetsActions(input, init)) return send();
      body = requestBody(input, init);
      signal = requestSignal(input, init);
    } catch {
      return send();
    }
    if (body === null) return send();
    if (typeof body === 'string') return handle(parseAction(body), send, signal);
    return body.then(text => handle(parseAction(text), send, signal), () => send());
  }

  try {
    window.fetch = guardedFetch;
  } catch {
    // A page that made the network function read-only keeps its own function.
  }
})();
</script><script data-metaai-app-links>(()=>{var at=Object.defineProperty;var r=(t,n)=>at(t,"name",{value:n,configurable:!0});(()=>{const t=window.open,n=window.fetch,o=HTMLAnchorElement.prototype.click,i=window.Worker,l=window.AbortController,a=URL.createObjectURL.bind(URL),c=Event.prototype.preventDefault,f=Event.prototype.stopPropagation,p=Event.prototype.stopImmediatePropagation,P=Object.getOwnPropertyDescriptor(Event.prototype,"defaultPrevented").get,k=Object.getOwnPropertyDescriptor(Event.prototype,"cancelBubble"),u="/__metaai/blobs/",C="/assets/_metaai/pdfjs-5.4.296/",M=100,L=16777216,y=32*1024*1024,h=4e3,g=new WeakMap,A=new WeakSet,d=[];let s=null,x=null,w=null,m=null,b=null;function v(t){if(typeof t!="string"||t.trim()==="")return null;let e;try{e=new URL(t,document.baseURI)}catch{return null}return(e.protocol==="http:"||e.protocol==="https:")&&e.origin===window.location.origin?e:null}r(v,"sameAppUrl");function $(t){const e=t.trim(),n=e.toLowerCase();return n===""||n==="_self"||n==="_parent"||n==="_top"?!1:![...document.getElementsByName(e)].some(t=>/^(IFRAME|OBJECT|EMBED)$/.test(t.tagName))}r($,"opensNewContext");function H(t){return/^\/(__metaai|api|assets)\//.test(t.pathname)}r(H,"isFileRoute");function I(t){const e=new URL(window.location.href);return t.hash!==""&&!/^#!?\//.test(t.hash)&&t.pathname===e.pathname&&t.search===e.search}r(I,"samePage");function N(t){return(t.querySelector("img[alt]")?.getAttribute("alt")||t.getAttribute("aria-label")||t.textContent||"").trim().slice(0,200)}r(N,"labelFor");function E(t,e){const n=document.createElement(t);return n.style.cssText=e,n}r(E,"styled");function B(t){const e=Uint8Array.from(atob(t.replace(/-/g,"+").replace(/_/g,"/")),t=>t.charCodeAt(0));return new TextDecoder("utf-8",{fatal:!0}).decode(e)}r(B,"textOf");function W(t){let e={disposition:t.searchParams.get("disposition")};try{const n=t.searchParams.get("token");n&&t.pathname.startsWith(u)&&(e=JSON.parse(B(n.split(".")[0]))||e)}catch{}return e.disposition==="attachment"}r(W,"isAttachment");function _(){try{const t=document.querySelectorAll(":modal");return t[t.length-1]||document.body}catch{return document.body}}r(_,"layerHost");function z(t,e){m===null&&(m=E("div","position:fixed;width:1px;height:1px;margin:-1px;padding:0;border:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap;"),m.setAttribute("role","status"),m.setAttribute("data-metaai-link-status","")),m.parentNode!==e&&e.append(m);const n=m;n.textContent="",window.setTimeout(()=>{n.textContent=t},100)}r(z,"announce");function V(){x?.remove();const t=_();w?.isConnected||(w=document.createElement("style"),w.textContent="[data-metaai-link-note]::backdrop{display:none!important;background:none!important;backdrop-filter:none!important}",(document.head||document.documentElement).append(w));const e="This app cannot open its pages in a new tab.",n=E("div","position:fixed;inset:auto 16px calc(var(--safe-area-inset-bottom, 0px) + 24px);z-index:2147483647;box-sizing:border-box;width:auto;height:auto;max-width:360px;margin:0 auto;padding:12px 16px;border:0;border-radius:10px;background:rgba(17,17,17,0.92);color:#fff;font:400 14px/1.4 system-ui,sans-serif;text-align:center;overflow:visible;pointer-events:none;");n.setAttribute("data-metaai-link-note",""),n.setAttribute("aria-hidden","true"),n.textContent=e;const o=typeof n.showPopover=="function";o&&n.setAttribute("popover","manual"),t.append(n),o&&n.showPopover(),x=n,z(e,t),window.setTimeout(()=>{n.remove(),x===n&&(x=null)},h)}r(V,"showNote");function q(t){for(const e of t)if(!(!(e instanceof Element)||e===document.body||!e.isConnected||typeof e.focus!="function")&&(e.focus({preventScroll:!0}),document.activeElement===e))return}r(q,"focusBack");function R(){if(s===null)return;const{root:t,opener:e,before:n,release:o}=s;s=null,t.open&&t.close(),t.remove();try{o?.()}catch{}q([e,n,...d.slice().reverse()])}r(R,"closeViewer");function T(t){const e=E("p","margin:0;font:400 15px/1.4 system-ui,sans-serif;text-align:center;");return e.textContent=t,e}r(T,"viewerMessage");function U(t){const e=Math.min(t.length-4,1024);for(let n=0;n<e;n++)if(t[n]===37&&t[n+1]===80&&t[n+2]===68&&t[n+3]===70&&t[n+4]===45)return!0;return!1}r(U,"isPdf");function j(t,e){const n=new Uint8Array(e);let o=0;for(const e of t)n.set(e,o),o+=e.length;return n}r(j,"joined");async function K(t){if(!t.body){const e=new Uint8Array(await t.arrayBuffer());if(e.length>y)throw new Error("The file is too large to show.");return U(e)?e:null}const e=t.body.getReader(),n=[];let o=0,i=!1;for(;;){const{done:t,value:l}=await e.read();if(t)break;if(n.push(l),o+=l.length,o>y)throw e.cancel().catch(()=>{}),new Error("The file is too large to show.");if(!i&&o>=1028){if(!U(j(n,o)))return e.cancel().catch(()=>{}),null;i=!0}}const l=j(n,o);return i||U(l)?l:null}r(K,"pdfBytes");function J(){if(b===null){const t=new URL(C,window.location.href).href;b=Promise.all([import(`${t}pdf.min.mjs`),Reflect.apply(n,window,[`${t}pdf.worker.min.mjs`]).then(t=>{if(!t.ok)throw new Error("The pdf.js worker is missing.");return t.blob()})]).then(([e,n])=>({pdfjs:e,base:t,workerUrl:a(new Blob([n],{type:"text/javascript"}))})),b.catch(()=>{b=null})}return b}r(J,"loadPdfLibrary");async function Y(t,o,a,c){if(s?.root!==o)return;const f=new l;s.release=()=>f.abort();const p=await Reflect.apply(n,window,[t,{signal:f.signal}]);if(!p.ok)throw new Error("The file is not available.");const P=await K(p);if(P===null)throw new Error("The file is not a PDF.");const{pdfjs:k,base:u,workerUrl:C}=await J();if(s?.root!==o)return;const y=new i(C,{type:"module"}),h=new k.PDFWorker({port:y}),g=k.getDocument({data:P,worker:h,isEvalSupported:!1,wasmUrl:`${u}wasm/`});let A=null;s.release=()=>{A?.disconnect(),g.destroy().finally(()=>{h.destroy(),y.terminate()})};const d=await g.promise;if(s?.root!==o)return;let x={width:612,height:792};try{x=(await d.getPage(1)).getViewport({scale:1})}catch{}if(s?.root!==o)return;const w=E("div","flex:1 1 auto;min-height:0;box-sizing:border-box;width:100%;max-width:820px;overflow:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch;");w.tabIndex=0,w.setAttribute("role","region"),w.setAttribute("aria-label",c||"PDF");const m=new Map,b=Math.min(d.numPages,M);for(let t=1;t<=b;t++){const e=E("canvas",`display:block;box-sizing:border-box;width:100%;aspect-ratio:${x.width} / ${x.height};margin:0 0 12px;background:#fff;border-radius:2px;`);e.setAttribute("role","img"),e.setAttribute("aria-label",`Page ${t} of ${d.numPages}`),m.set(e,{number:t,busy:!1,drawing:null,drawn:!1,failed:!1,near:!1}),w.append(e)}d.numPages>b&&w.append(T(`This viewer shows the first ${b} of ${d.numPages} pages.`));const v=r(async(t,e)=>{if(!(e.busy||e.drawn||e.failed)){e.busy=!0;try{const n=await d.getPage(e.number);if(!e.near)return;const o=n.getViewport({scale:1});t.style.aspectRatio=`${o.width} / ${o.height}`;const i=Math.sqrt(L/(o.width*o.height)),l=Math.min(t.clientWidth*Math.min(window.devicePixelRatio||1,3)/o.width,i),a=n.getViewport({scale:l});t.width=Math.floor(a.width),t.height=Math.floor(a.height),e.drawing=n.render({canvasContext:t.getContext("2d"),viewport:a}),await e.drawing.promise,e.drawn=!0}catch(n){n?.name!=="RenderingCancelledException"&&(e.failed=!0,A?.unobserve(t),t.replaceWith(T(`Page ${e.number} cannot be shown.`)))}finally{e.drawing=null,e.busy=!1}e.near&&!e.drawn&&await v(t,e)}},"draw");A=new IntersectionObserver(t=>{for(const e of t){const t=m.get(e.target);t.near=e.isIntersecting,e.isIntersecting?v(e.target,t).catch(()=>{}):(t.drawn||t.busy)&&(t.drawing?.cancel(),t.drawn=!1,e.target.width=0,e.target.height=0)}},{root:w,rootMargin:"200% 0px"}),a.replaceWith(w);for(const t of m.keys())A.observe(t)}r(Y,"showPdf");function D(t,e,n){const o=document.activeElement;R();const i=typeof HTMLDialogElement=="function"&&typeof HTMLDialogElement.prototype.showModal=="function",l="var(--safe-area-inset-top, 0px)",a=E(i?"dialog":"div",`position:fixed;inset:0;z-index:2147483647;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;box-sizing:border-box;width:100%;height:100%;max-width:none;max-height:none;margin:0;border:0;padding:calc(${l} + 68px) 16px 24px;background:rgba(0,0,0,0.88);color:#fff;overflow:hidden;overscroll-behavior:contain;pointer-events:auto;`);a.setAttribute("data-metaai-file-viewer",""),a.setAttribute("aria-label",e||"File"),i||(a.setAttribute("role","dialog"),a.setAttribute("aria-modal","true"));const f=E("button",`position:absolute;top:calc(${l} + 12px);right:12px;width:44px;height:44px;padding:0;border:0;border-radius:22px;background:rgba(255,255,255,0.18);color:#fff;font:400 28px/44px system-ui,sans-serif;cursor:pointer;pointer-events:auto;`);f.type="button",f.textContent="\xD7",f.setAttribute("aria-label","Close"),f.setAttribute("data-metaai-file-viewer-close","");const p=E("img","display:block;flex:0 1 auto;min-height:0;max-width:100%;max-height:100%;object-fit:contain;border-radius:4px;");p.alt=e,p.addEventListener("error",()=>{const n=T("Loading\u2026");p.replaceWith(n),Y(t,a,n,e).catch(()=>{n.isConnected&&n.replaceWith(T("This file cannot be shown here."))})},{once:!0}),p.src=t,a.append(f,p),a.addEventListener("cancel",t=>{Reflect.apply(c,t,[]),s?.root===a&&R()}),a.addEventListener("close",()=>{s?.root===a&&R()}),s={root:a,opener:n,before:o,release:null},document.body.append(a),i&&a.showModal(),f.focus({preventScroll:!0})}r(D,"showViewer");function G(t,e,o){const i=new AbortController;Reflect.apply(n,window,[t.href,{signal:i.signal}]).then(n=>{i.abort(),n.ok?window.location.assign(t.href):D(t.href,e,o)},()=>D(t.href,e,o))}r(G,"download");function S(t,e,n){H(t)?W(t)?G(t,e,n):D(t.href,e,n):I(t)?window.location.hash=t.hash:V()}r(S,"openOutside");function Q(n,o){let i=null,l=0,a=n.href;const c=r(e=>{try{const n=v(String(e));if(n===null){i!==null&&s===i&&R(),i=null,l=0,Reflect.apply(t,window,[String(e)]);return}const c=s;S(n,"",o),i=s!==c?s:null,l=i===null?Date.now()+h:0,a=n.href}catch{}},"go"),f={get href(){return a},set href(t){c(t)},assign:c,replace:c,reload(){},toString:r(()=>a,"toString")};return c(n.href),{opener:null,get closed(){return i!==null?s!==i:Date.now()>=l},get location(){return f},set location(t){c(t)},focus(){},blur(){},close(){i!==null&&s===i&&R(),i=null,l=0},postMessage(){},addEventListener(){},removeEventListener(){}}}r(Q,"standIn");function X(t){if(s===null)return!1;const e=t.relatedTarget;return t.composedPath().includes(s.root)||e instanceof Node&&s.root.contains(e)}r(X,"insideViewer");function Z(t){const e=[...s.root.querySelectorAll('button, a[href], [tabindex="0"]')],n=e.indexOf(document.activeElement);(t.shiftKey?e[n<=0?e.length-1:n-1]:e[n<0||n===e.length-1?0:n+1])?.focus()}r(Z,"moveFocus");function tt(t){try{if(s!==null&&!s.root.isConnected&&(s=null),s===null){t.type==="focusin"&&t.target instanceof Element&&d[d.length-1]!==t.target&&(d.push(t.target),d.length>5&&d.shift());return}if(t.type==="keydown"&&(t.key==="Escape"||t.key==="Tab")){Reflect.apply(c,t,[]),Reflect.apply(p,t,[]),t.key==="Escape"?R():Z(t);return}if(!X(t)||(Reflect.apply(p,t,[]),t.type!=="click"))return;if(t.detail>1){Reflect.apply(c,t,[]);return}const e=t.target;(e===s.root||e instanceof Element&&e.closest("[data-metaai-file-viewer-close]"))&&R()}catch{}}r(tt,"shield");function et(t,e){return t instanceof HTMLInputElement?/^(checkbox|radio|file|color)$/.test(t.type)||/^(submit|reset|image)$/.test(t.type)&&t.form!==null:t instanceof HTMLButtonElement?t.type!=="button"&&t.form!==null:t instanceof HTMLLabelElement?t.control!==null&&!t.control.contains(e):t instanceof HTMLMediaElement?t.controls:t instanceof HTMLElement&&t.tagName==="SUMMARY"&&t.parentElement?.tagName==="DETAILS"}r(et,"ownClickAction");function nt(t){for(const e of t){if(e instanceof Element&&e.matches("a[href], area[href]"))return e;if(et(e,t[0]))return null}return null}r(nt,"anchorFor");function ot(t){const e=g.get(t);if(!(e===void 0||e.held)){g.delete(t);try{if(e.host.removeEventListener(t.type,e.last),Reflect.apply(P,t,[]))return;e.done=!0,Reflect.apply(c,t,[]),S(e.url,e.label,e.opener)}catch{}}}r(ot,"decide");function rt(t){const e=g.get(t);if(e!==void 0){g.delete(t);try{e.host.removeEventListener(t.type,e.last),e.held&&!e.appCancelled&&S(e.url,e.label,e.opener)}catch{}}}r(rt,"settle");function it(t,n){const o=[];for(const i of t)try{const t=i[n];if(typeof t!="function"||A.has(t))continue;const l=r(function(...e){const n=Reflect.apply(t,this,e),o=n===!1?g.get(e[0]):void 0;return o&&(o.appCancelled=!0),n},"wrapper");A.add(l),i[n]=l,o.push(()=>{i[n]===l&&(i[n]=t)})}catch{}return()=>o.forEach(t=>t())}r(it,"watchHandlers");function O(t,n,o,i,l,a){const u={url:n,label:o,opener:i,host:l,held:!1,done:!1,appCancelled:!1,last:null};u.last=e=>{e===t&&ot(t)},g.set(t,u),l.addEventListener(t.type,u.last);const C=it(a,`on${t.type}`),M=r(()=>{C(),rt(t)},"end");window.setTimeout(M,0);const L=r(()=>{u.held||u.done||g.get(t)!==u||(u.held=!0,Reflect.apply(P,t,[])?u.appCancelled=!0:Reflect.apply(c,t,[]))},"hold"),y=r(t=>u.held||u.done?u.appCancelled:Reflect.apply(P,t,[]),"appView"),h=r((e,n)=>Object.defineProperty(t,e,{configurable:!0,...n}),"define");return h("stopPropagation",{writable:!0,value(){return L(),Reflect.apply(f,this,arguments)}}),h("stopImmediatePropagation",{writable:!0,value(){return L(),Reflect.apply(p,this,arguments)}}),h("preventDefault",{writable:!0,value(){return u.appCancelled=!0,Reflect.apply(c,this,arguments)}}),h("defaultPrevented",{get(){return y(this)}}),h("returnValue",{get(){return!y(this)},set(t){t||(u.appCancelled=!0,Reflect.apply(c,this,[]))}}),k?.get&&k.set&&h("cancelBubble",{get(){return Reflect.apply(k.get,this,[])},set(t){t&&L(),Reflect.apply(k.set,this,[t])}}),M}r(O,"track");function F(t){try{if(!t.cancelable||t.button!==(t.type==="auxclick"?1:0))return;const e=t.composedPath(),n=nt(e);if(!n||n.hasAttribute("download")||n.isContentEditable||!t.bubbles&&e[0]!==n)return;const o=v(n.getAttribute("href"));if(o===null)return;(t.type==="auxclick"||t.ctrlKey||t.metaKey||t.shiftKey||$(n.getAttribute("target")||""))&&O(t,o,N(n),n,t.bubbles?window:n,e)}catch{}}r(F,"remember");try{for(const t of["pointerdown","pointerup","mousedown","mouseup","touchstart","touchend","click","auxclick","dblclick","focusin","focusout","keydown","keyup"])window.addEventListener(t,tt,!0);window.addEventListener("click",F,!0),window.addEventListener("auxclick",F,!0),window.open=r(function(n,o){try{const t=o==null?"":String(o);if(t.trim()===""||$(t)){const t=v(n==null?"":String(n));if(t!==null)return Q(t,document.activeElement)}}catch{}return Reflect.apply(t,this,arguments)},"open"),HTMLAnchorElement.prototype.click=r(function(){try{if(!this.isConnected&&!this.hasAttribute("download")){const t=v(this.getAttribute("href"));if(t!==null&&$(this.getAttribute("target")||"")){const e=new MouseEvent("click",{bubbles:!0,cancelable:!0,composed:!0,view:window}),n=[];for(let t=this;t!==null;t=t.parentNode)n.push(t);const o=O(e,t,N(this),document.activeElement,this.getRootNode(),n);this.dispatchEvent(e),o();return}}}catch{}return Reflect.apply(o,this,arguments)},"click")}catch{}})();})();
</script>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>React Artifact</title>
  <script data-metaai-device-permissions="1">(function installDevicePermissionRuntime() {
  if (window.parent === window)
    return;
  let parentOrigin;
  try {
    const embeddingOrigin = window.location.ancestorOrigins?.[0] || document.referrer, { hostname, origin, port, protocol } = new URL(embeddingOrigin), supportedHost = hostname === "meta.ai" || hostname === "ecto1.ai" || [".meta.ai", ".ecto1.ai", ".internalfb.com", ".hatch.club"].some((suffix) => hostname.endsWith(suffix));
    if (hostname === "localhost" && (protocol === "http:" || protocol === "https:") || protocol === "https:" && port === "" && supportedHost)
      parentOrigin = origin;
  } catch {
    return;
  }
  if (!parentOrigin)
    return;
  function request(capability) {
    try {
      const policy = document.permissionsPolicy || document.featurePolicy;
      if (navigator.userActivation?.isActive === !0 && policy?.allowsFeature(capability) === !1)
        window.parent.postMessage({ type: "ecto:artifact-device-permission-request", version: 1, capability }, parentOrigin);
    } catch {}
  }
  function hasAudio(constraints) {
    for (let value = constraints;value != null; value = Object.getPrototypeOf(value)) {
      const descriptor = Object.getOwnPropertyDescriptor(value, "audio");
      if (descriptor)
        return Boolean(descriptor.value);
    }
    return !1;
  }
  function wrap(receiver, name, capability, enabled) {
    try {
      if ((document.permissionsPolicy || document.featurePolicy)?.allowsFeature(capability) !== !1)
        return;
      const native = receiver?.[name];
      if (typeof native !== "function")
        return;
      receiver[name] = function() {
        try {
          if (this === receiver && enabled(arguments))
            request(capability);
        } catch {}
        return Reflect.apply(native, this, arguments);
      };
    } catch {}
  }
  wrap(navigator.mediaDevices, "getUserMedia", "microphone", (args) => hasAudio(args[0]));
  const hasPositionCallback = (args) => typeof args[0] === "function";
  wrap(navigator.geolocation, "getCurrentPosition", "geolocation", hasPositionCallback);
  wrap(navigator.geolocation, "watchPosition", "geolocation", hasPositionCallback);
})();</script>
  <style>@import url('https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,600;9..144,700&family=IBM+Plex+Mono:wght@400;500;600&family=Inter:wght@400;500;600;700&display=swap');

*, ::before, ::after{
  --tw-border-spacing-x: 0;
  --tw-border-spacing-y: 0;
  --tw-translate-x: 0;
  --tw-translate-y: 0;
  --tw-rotate: 0;
  --tw-skew-x: 0;
  --tw-skew-y: 0;
  --tw-scale-x: 1;
  --tw-scale-y: 1;
  --tw-pan-x:  ;
  --tw-pan-y:  ;
  --tw-pinch-zoom:  ;
  --tw-scroll-snap-strictness: proximity;
  --tw-gradient-from-position:  ;
  --tw-gradient-via-position:  ;
  --tw-gradient-to-position:  ;
  --tw-ordinal:  ;
  --tw-slashed-zero:  ;
  --tw-numeric-figure:  ;
  --tw-numeric-spacing:  ;
  --tw-numeric-fraction:  ;
  --tw-ring-inset:  ;
  --tw-ring-offset-width: 0px;
  --tw-ring-offset-color: #fff;
  --tw-ring-color: rgb(59 130 246 / 0.5);
  --tw-ring-offset-shadow: 0 0 #0000;
  --tw-ring-shadow: 0 0 #0000;
  --tw-shadow: 0 0 #0000;
  --tw-shadow-colored: 0 0 #0000;
  --tw-blur:  ;
  --tw-brightness:  ;
  --tw-contrast:  ;
  --tw-grayscale:  ;
  --tw-hue-rotate:  ;
  --tw-invert:  ;
  --tw-saturate:  ;
  --tw-sepia:  ;
  --tw-drop-shadow:  ;
  --tw-backdrop-blur:  ;
  --tw-backdrop-brightness:  ;
  --tw-backdrop-contrast:  ;
  --tw-backdrop-grayscale:  ;
  --tw-backdrop-hue-rotate:  ;
  --tw-backdrop-invert:  ;
  --tw-backdrop-opacity:  ;
  --tw-backdrop-saturate:  ;
  --tw-backdrop-sepia:  ;
  --tw-contain-size:  ;
  --tw-contain-layout:  ;
  --tw-contain-paint:  ;
  --tw-contain-style:  ;
}

::backdrop{
  --tw-border-spacing-x: 0;
  --tw-border-spacing-y: 0;
  --tw-translate-x: 0;
  --tw-translate-y: 0;
  --tw-rotate: 0;
  --tw-skew-x: 0;
  --tw-skew-y: 0;
  --tw-scale-x: 1;
  --tw-scale-y: 1;
  --tw-pan-x:  ;
  --tw-pan-y:  ;
  --tw-pinch-zoom:  ;
  --tw-scroll-snap-strictness: proximity;
  --tw-gradient-from-position:  ;
  --tw-gradient-via-position:  ;
  --tw-gradient-to-position:  ;
  --tw-ordinal:  ;
  --tw-slashed-zero:  ;
  --tw-numeric-figure:  ;
  --tw-numeric-spacing:  ;
  --tw-numeric-fraction:  ;
  --tw-ring-inset:  ;
  --tw-ring-offset-width: 0px;
  --tw-ring-offset-color: #fff;
  --tw-ring-color: rgb(59 130 246 / 0.5);
  --tw-ring-offset-shadow: 0 0 #0000;
  --tw-ring-shadow: 0 0 #0000;
  --tw-shadow: 0 0 #0000;
  --tw-shadow-colored: 0 0 #0000;
  --tw-blur:  ;
  --tw-brightness:  ;
  --tw-contrast:  ;
  --tw-grayscale:  ;
  --tw-hue-rotate:  ;
  --tw-invert:  ;
  --tw-saturate:  ;
  --tw-sepia:  ;
  --tw-drop-shadow:  ;
  --tw-backdrop-blur:  ;
  --tw-backdrop-brightness:  ;
  --tw-backdrop-contrast:  ;
  --tw-backdrop-grayscale:  ;
  --tw-backdrop-hue-rotate:  ;
  --tw-backdrop-invert:  ;
  --tw-backdrop-opacity:  ;
  --tw-backdrop-saturate:  ;
  --tw-backdrop-sepia:  ;
  --tw-contain-size:  ;
  --tw-contain-layout:  ;
  --tw-contain-paint:  ;
  --tw-contain-style:  ;
}

/*
! tailwindcss v3.4.18 | MIT License | https://tailwindcss.com
*/

/*
1. Prevent padding and border from affecting element width. (https://github.com/mozdevs/cssremedy/issues/4)
2. Allow adding a border to an element by just adding a border-width. (https://github.com/tailwindcss/tailwindcss/pull/116)
*/

*,
::before,
::after {
  box-sizing: border-box;
  /* 1 */
  border-width: 0;
  /* 2 */
  border-style: solid;
  /* 2 */
  border-color: #e5e7eb;
  /* 2 */
}

::before,
::after {
  --tw-content: '';
}

/*
1. Use a consistent sensible line-height in all browsers.
2. Prevent adjustments of font size after orientation changes in iOS.
3. Use a more readable tab size.
4. Use the user's configured `sans` font-family by default.
5. Use the user's configured `sans` font-feature-settings by default.
6. Use the user's configured `sans` font-variation-settings by default.
7. Disable tap highlights on iOS
*/

html,
:host {
  line-height: 1.5;
  /* 1 */
  -webkit-text-size-adjust: 100%;
  /* 2 */
  -moz-tab-size: 4;
  /* 3 */
  -o-tab-size: 4;
     tab-size: 4;
  /* 3 */
  font-family: ui-sans-serif, system-ui, sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol", "Noto Color Emoji";
  /* 4 */
  font-feature-settings: normal;
  /* 5 */
  font-variation-settings: normal;
  /* 6 */
  -webkit-tap-highlight-color: transparent;
  /* 7 */
}

/*
1. Remove the margin in all browsers.
2. Inherit line-height from `html` so users can set them as a class directly on the `html` element.
*/

body {
  margin: 0;
  /* 1 */
  line-height: inherit;
  /* 2 */
}

/*
1. Add the correct height in Firefox.
2. Correct the inheritance of border color in Firefox. (https://bugzilla.mozilla.org/show_bug.cgi?id=190655)
3. Ensure horizontal rules are visible by default.
*/

hr {
  height: 0;
  /* 1 */
  color: inherit;
  /* 2 */
  border-top-width: 1px;
  /* 3 */
}

/*
Add the correct text decoration in Chrome, Edge, and Safari.
*/

abbr:where([title]) {
  -webkit-text-decoration: underline dotted;
          text-decoration: underline dotted;
}

/*
Remove the default font size and weight for headings.
*/

h1,
h2,
h3,
h4,
h5,
h6 {
  font-size: inherit;
  font-weight: inherit;
}

/*
Reset links to optimize for opt-in styling instead of opt-out.
*/

a {
  color: inherit;
  text-decoration: inherit;
}

/*
Add the correct font weight in Edge and Safari.
*/

b,
strong {
  font-weight: bolder;
}

/*
1. Use the user's configured `mono` font-family by default.
2. Use the user's configured `mono` font-feature-settings by default.
3. Use the user's configured `mono` font-variation-settings by default.
4. Correct the odd `em` font sizing in all browsers.
*/

code,
kbd,
samp,
pre {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
  /* 1 */
  font-feature-settings: normal;
  /* 2 */
  font-variation-settings: normal;
  /* 3 */
  font-size: 1em;
  /* 4 */
}

/*
Add the correct font size in all browsers.
*/

small {
  font-size: 80%;
}

/*
Prevent `sub` and `sup` elements from affecting the line height in all browsers.
*/

sub,
sup {
  font-size: 75%;
  line-height: 0;
  position: relative;
  vertical-align: baseline;
}

sub {
  bottom: -0.25em;
}

sup {
  top: -0.5em;
}

/*
1. Remove text indentation from table contents in Chrome and Safari. (https://bugs.chromium.org/p/chromium/issues/detail?id=999088, https://bugs.webkit.org/show_bug.cgi?id=201297)
2. Correct table border color inheritance in all Chrome and Safari. (https://bugs.chromium.org/p/chromium/issues/detail?id=935729, https://bugs.webkit.org/show_bug.cgi?id=195016)
3. Remove gaps between table borders by default.
*/

table {
  text-indent: 0;
  /* 1 */
  border-color: inherit;
  /* 2 */
  border-collapse: collapse;
  /* 3 */
}

/*
1. Change the font styles in all browsers.
2. Remove the margin in Firefox and Safari.
3. Remove default padding in all browsers.
*/

button,
input,
optgroup,
select,
textarea {
  font-family: inherit;
  /* 1 */
  font-feature-settings: inherit;
  /* 1 */
  font-variation-settings: inherit;
  /* 1 */
  font-size: 100%;
  /* 1 */
  font-weight: inherit;
  /* 1 */
  line-height: inherit;
  /* 1 */
  letter-spacing: inherit;
  /* 1 */
  color: inherit;
  /* 1 */
  margin: 0;
  /* 2 */
  padding: 0;
  /* 3 */
}

/*
Remove the inheritance of text transform in Edge and Firefox.
*/

button,
select {
  text-transform: none;
}

/*
1. Correct the inability to style clickable types in iOS and Safari.
2. Remove default button styles.
*/

button,
input:where([type='button']),
input:where([type='reset']),
input:where([type='submit']) {
  -webkit-appearance: button;
  /* 1 */
  background-color: transparent;
  /* 2 */
  background-image: none;
  /* 2 */
}

/*
Use the modern Firefox focus style for all focusable elements.
*/

:-moz-focusring {
  outline: auto;
}

/*
Remove the additional `:invalid` styles in Firefox. (https://github.com/mozilla/gecko-dev/blob/2f9eacd9d3d995c937b4251a5557d95d494c9be1/layout/style/res/forms.css#L728-L737)
*/

:-moz-ui-invalid {
  box-shadow: none;
}

/*
Add the correct vertical alignment in Chrome and Firefox.
*/

progress {
  vertical-align: baseline;
}

/*
Correct the cursor style of increment and decrement buttons in Safari.
*/

::-webkit-inner-spin-button,
::-webkit-outer-spin-button {
  height: auto;
}

/*
1. Correct the odd appearance in Chrome and Safari.
2. Correct the outline style in Safari.
*/

[type='search'] {
  -webkit-appearance: textfield;
  /* 1 */
  outline-offset: -2px;
  /* 2 */
}

/*
Remove the inner padding in Chrome and Safari on macOS.
*/

::-webkit-search-decoration {
  -webkit-appearance: none;
}

/*
1. Correct the inability to style clickable types in iOS and Safari.
2. Change font properties to `inherit` in Safari.
*/

::-webkit-file-upload-button {
  -webkit-appearance: button;
  /* 1 */
  font: inherit;
  /* 2 */
}

/*
Add the correct display in Chrome and Safari.
*/

summary {
  display: list-item;
}

/*
Removes the default spacing and border for appropriate elements.
*/

blockquote,
dl,
dd,
h1,
h2,
h3,
h4,
h5,
h6,
hr,
figure,
p,
pre {
  margin: 0;
}

fieldset {
  margin: 0;
  padding: 0;
}

legend {
  padding: 0;
}

ol,
ul,
menu {
  list-style: none;
  margin: 0;
  padding: 0;
}

/*
Reset default styling for dialogs.
*/

dialog {
  padding: 0;
}

/*
Prevent resizing textareas horizontally by default.
*/

textarea {
  resize: vertical;
}

/*
1. Reset the default placeholder opacity in Firefox. (https://github.com/tailwindlabs/tailwindcss/issues/3300)
2. Set the default placeholder color to the user's configured gray 400 color.
*/

input::-moz-placeholder, textarea::-moz-placeholder {
  opacity: 1;
  /* 1 */
  color: #9ca3af;
  /* 2 */
}

input::placeholder,
textarea::placeholder {
  opacity: 1;
  /* 1 */
  color: #9ca3af;
  /* 2 */
}

/*
Set the default cursor for buttons.
*/

button,
[role="button"] {
  cursor: pointer;
}

/*
Make sure disabled buttons don't get the pointer cursor.
*/

:disabled {
  cursor: default;
}

/*
1. Make replaced elements `display: block` by default. (https://github.com/mozdevs/cssremedy/issues/14)
2. Add `vertical-align: middle` to align replaced elements more sensibly by default. (https://github.com/jensimmons/cssremedy/issues/14#issuecomment-634934210)
   This can trigger a poorly considered lint error in some tools but is included by design.
*/

img,
svg,
video,
canvas,
audio,
iframe,
embed,
object {
  display: block;
  /* 1 */
  vertical-align: middle;
  /* 2 */
}

/*
Constrain images and videos to the parent width and preserve their intrinsic aspect ratio. (https://github.com/mozdevs/cssremedy/issues/14)
*/

img,
video {
  max-width: 100%;
  height: auto;
}

/* Make elements with the HTML hidden attribute stay hidden by default */

[hidden]:where(:not([hidden="until-found"])) {
  display: none;
}

.absolute{
  position: absolute;
}

.relative{
  position: relative;
}

.right-2{
  right: 0.5rem;
}

.top-1\/2{
  top: 50%;
}

.mx-auto{
  margin-left: auto;
  margin-right: auto;
}

.mb-1\.5{
  margin-bottom: 0.375rem;
}

.mb-2{
  margin-bottom: 0.5rem;
}

.mt-1{
  margin-top: 0.25rem;
}

.mt-2{
  margin-top: 0.5rem;
}

.mt-3{
  margin-top: 0.75rem;
}

.mt-4{
  margin-top: 1rem;
}

.mt-5{
  margin-top: 1.25rem;
}

.mt-6{
  margin-top: 1.5rem;
}

.mt-8{
  margin-top: 2rem;
}

.block{
  display: block;
}

.inline-block{
  display: inline-block;
}

.flex{
  display: flex;
}

.grid{
  display: grid;
}

.h-3\.5{
  height: 0.875rem;
}

.h-4{
  height: 1rem;
}

.h-5{
  height: 1.25rem;
}

.h-9{
  height: 2.25rem;
}

.h-fit{
  height: -moz-fit-content;
  height: fit-content;
}

.min-h-\[48px\]{
  min-height: 48px;
}

.min-h-\[50px\]{
  min-height: 50px;
}

.w-3\.5{
  width: 0.875rem;
}

.w-4{
  width: 1rem;
}

.w-5{
  width: 1.25rem;
}

.w-9{
  width: 2.25rem;
}

.w-full{
  width: 100%;
}

.max-w-\[1120px\]{
  max-width: 1120px;
}

.max-w-\[620px\]{
  max-width: 620px;
}

.shrink-0{
  flex-shrink: 0;
}

.-translate-y-1\/2{
  --tw-translate-y: -50%;
  transform: translate(var(--tw-translate-x), var(--tw-translate-y)) rotate(var(--tw-rotate)) skewX(var(--tw-skew-x)) skewY(var(--tw-skew-y)) scaleX(var(--tw-scale-x)) scaleY(var(--tw-scale-y));
}

.flex-wrap{
  flex-wrap: wrap;
}

.items-start{
  align-items: flex-start;
}

.items-center{
  align-items: center;
}

.justify-center{
  justify-content: center;
}

.justify-between{
  justify-content: space-between;
}

.gap-1\.5{
  gap: 0.375rem;
}

.gap-2{
  gap: 0.5rem;
}

.gap-3{
  gap: 0.75rem;
}

.gap-4{
  gap: 1rem;
}

.gap-5{
  gap: 1.25rem;
}

.gap-6{
  gap: 1.5rem;
}

.space-y-5 > :not([hidden]) ~ :not([hidden]){
  --tw-space-y-reverse: 0;
  margin-top: calc(1.25rem * calc(1 - var(--tw-space-y-reverse)));
  margin-bottom: calc(1.25rem * var(--tw-space-y-reverse));
}

.overflow-x-clip{
  overflow-x: clip;
}

.break-all{
  word-break: break-all;
}

.rounded-\[20px\]{
  border-radius: 20px;
}

.rounded-\[22px\]{
  border-radius: 22px;
}

.rounded-full{
  border-radius: 9999px;
}

.rounded-lg{
  border-radius: 0.5rem;
}

.rounded-xl{
  border-radius: 0.75rem;
}

.border{
  border-width: 1px;
}

.border-\[\#f0b9a0\]{
  --tw-border-opacity: 1;
  border-color: rgb(240 185 160 / var(--tw-border-opacity, 1));
}

.border-\[var\(--line\)\]{
  border-color: var(--line);
}

.bg-\[\#141814\]{
  --tw-bg-opacity: 1;
  background-color: rgb(20 24 20 / var(--tw-bg-opacity, 1));
}

.bg-\[\#faf7ee\]{
  --tw-bg-opacity: 1;
  background-color: rgb(250 247 238 / var(--tw-bg-opacity, 1));
}

.bg-\[\#fff3ec\]{
  --tw-bg-opacity: 1;
  background-color: rgb(255 243 236 / var(--tw-bg-opacity, 1));
}

.bg-\[var\(--accent\)\]{
  background-color: var(--accent);
}

.bg-\[var\(--accent-soft\)\]{
  background-color: var(--accent-soft);
}

.bg-\[var\(--ink\)\]{
  background-color: var(--ink);
}

.bg-\[var\(--mint\)\]{
  background-color: var(--mint);
}

.bg-\[var\(--surface\)\]{
  background-color: var(--surface);
}

.bg-\[var\(--surface-2\)\]{
  background-color: var(--surface-2);
}

.bg-white{
  --tw-bg-opacity: 1;
  background-color: rgb(255 255 255 / var(--tw-bg-opacity, 1));
}

.p-2{
  padding: 0.5rem;
}

.p-4{
  padding: 1rem;
}

.p-5{
  padding: 1.25rem;
}

.px-3{
  padding-left: 0.75rem;
  padding-right: 0.75rem;
}

.px-3\.5{
  padding-left: 0.875rem;
  padding-right: 0.875rem;
}

.px-4{
  padding-left: 1rem;
  padding-right: 1rem;
}

.py-1\.5{
  padding-top: 0.375rem;
  padding-bottom: 0.375rem;
}

.py-2{
  padding-top: 0.5rem;
  padding-bottom: 0.5rem;
}

.py-2\.5{
  padding-top: 0.625rem;
  padding-bottom: 0.625rem;
}

.py-3{
  padding-top: 0.75rem;
  padding-bottom: 0.75rem;
}

.pb-14{
  padding-bottom: 3.5rem;
}

.pr-12{
  padding-right: 3rem;
}

.pt-5{
  padding-top: 1.25rem;
}

.text-2xl{
  font-size: 1.5rem;
  line-height: 2rem;
}

.text-\[11px\]{
  font-size: 11px;
}

.text-\[12\.5px\]{
  font-size: 12.5px;
}

.text-\[13px\]{
  font-size: 13px;
}

.text-\[15px\]{
  font-size: 15px;
}

.text-\[16px\]{
  font-size: 16px;
}

.text-\[clamp\(2\.4rem\2c 6vw\2c 4\.4rem\)\]{
  font-size: clamp(2.4rem,6vw,4.4rem);
}

.text-base{
  font-size: 1rem;
  line-height: 1.5rem;
}

.text-lg{
  font-size: 1.125rem;
  line-height: 1.75rem;
}

.text-sm{
  font-size: 0.875rem;
  line-height: 1.25rem;
}

.text-xl{
  font-size: 1.25rem;
  line-height: 1.75rem;
}

.text-xs{
  font-size: 0.75rem;
  line-height: 1rem;
}

.font-bold{
  font-weight: 700;
}

.font-medium{
  font-weight: 500;
}

.font-normal{
  font-weight: 400;
}

.font-semibold{
  font-weight: 600;
}

.uppercase{
  text-transform: uppercase;
}

.leading-5{
  line-height: 1.25rem;
}

.leading-6{
  line-height: 1.5rem;
}

.leading-7{
  line-height: 1.75rem;
}

.leading-\[0\.98\]{
  line-height: 0.98;
}

.tracking-\[0\.16em\]{
  letter-spacing: 0.16em;
}

.tracking-tight{
  letter-spacing: -0.025em;
}

.tracking-wider{
  letter-spacing: 0.05em;
}

.text-\[\#5b4238\]{
  --tw-text-opacity: 1;
  color: rgb(91 66 56 / var(--tw-text-opacity, 1));
}

.text-\[\#e8e6dd\]{
  --tw-text-opacity: 1;
  color: rgb(232 230 221 / var(--tw-text-opacity, 1));
}

.text-\[var\(--accent\)\]{
  color: var(--accent);
}

.text-\[var\(--gold\)\]{
  color: var(--gold);
}

.text-\[var\(--ink\)\]{
  color: var(--ink);
}

.text-\[var\(--muted\)\]{
  color: var(--muted);
}

.text-white{
  --tw-text-opacity: 1;
  color: rgb(255 255 255 / var(--tw-text-opacity, 1));
}

.text-white\/55{
  color: rgb(255 255 255 / 0.55);
}

.text-white\/80{
  color: rgb(255 255 255 / 0.8);
}

.underline{
  text-decoration-line: underline;
}

.shadow-lg{
  --tw-shadow: 0 10px 15px -3px rgb(0 0 0 / 0.1), 0 4px 6px -4px rgb(0 0 0 / 0.1);
  --tw-shadow-colored: 0 10px 15px -3px var(--tw-shadow-color), 0 4px 6px -4px var(--tw-shadow-color);
  box-shadow: var(--tw-ring-offset-shadow, 0 0 #0000), var(--tw-ring-shadow, 0 0 #0000), var(--tw-shadow);
}

.outline-none{
  outline: 2px solid transparent;
  outline-offset: 2px;
}

.\[overflow-wrap\:anywhere\]{
  overflow-wrap: anywhere;
}

:root {
  --bg: #f2eee3;
  --surface: #fffdf6;
  --surface-2: #141814;
  --ink: #181a16;
  --muted: #68655a;
  --line: #ddd6c2;
  --accent: #d9480f;
  --accent-soft: #ffe4d3;
  --mint: #d8ecc0;
  --gold: #f2c94c;
}

* {
  box-sizing: border-box;
}

html {
  background: var(--bg);
}

body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: Inter, system-ui, sans-serif;
}

.font-display {
  font-family: Fraunces, Georgia, serif;
}

.font-mono2 {
  font-family: "IBM Plex Mono", ui-monospace, monospace;
}

input, textarea {
  font-family: inherit;
  overflow-wrap: anywhere;
}

::-moz-selection {
  background: var(--gold);
  color: #181a16;
}

::selection {
  background: var(--gold);
  color: #181a16;
}

.hover\:bg-\[\#b93a0a\]:hover{
  --tw-bg-opacity: 1;
  background-color: rgb(185 58 10 / var(--tw-bg-opacity, 1));
}

.hover\:text-\[var\(--ink\)\]:hover{
  color: var(--ink);
}

.focus\:border-\[var\(--accent\)\]:focus{
  border-color: var(--accent);
}

.focus\:ring-2:focus{
  --tw-ring-offset-shadow: var(--tw-ring-inset) 0 0 0 var(--tw-ring-offset-width) var(--tw-ring-offset-color);
  --tw-ring-shadow: var(--tw-ring-inset) 0 0 0 calc(2px + var(--tw-ring-offset-width)) var(--tw-ring-color);
  box-shadow: var(--tw-ring-offset-shadow), var(--tw-ring-shadow), var(--tw-shadow, 0 0 #0000);
}

.focus\:ring-\[\#d9480f22\]:focus{
  --tw-ring-color: #d9480f22;
}

@media (min-width: 640px){
  .sm\:grid-cols-2{
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .sm\:grid-cols-4{
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }

  .sm\:p-6{
    padding: 1.5rem;
  }

  .sm\:px-6{
    padding-left: 1.5rem;
    padding-right: 1.5rem;
  }

  .sm\:pt-7{
    padding-top: 1.75rem;
  }
}

@media (min-width: 1024px){
  .lg\:grid-cols-\[1\.05fr_0\.95fr\]{
    grid-template-columns: 1.05fr 0.95fr;
  }

  .lg\:grid-cols-\[1fr_1\.15fr\]{
    grid-template-columns: 1fr 1.15fr;
  }

  .lg\:items-end{
    align-items: flex-end;
  }
}
</style>
</head>
<body>
  <div id="root"></div>
  
  <script type="module">var ff=Object.create;var{getPrototypeOf:df,defineProperty:Kl,getOwnPropertyNames:pf}=Object;var mf=Object.prototype.hasOwnProperty;var Ve=(e,t,n)=>{n=e!=null?ff(df(e)):{};let r=t||!e||!e.__esModule?Kl(n,"default",{value:e,enumerable:!0}):n;for(let l of pf(e))if(!mf.call(r,l))Kl(r,l,{get:()=>e[l],enumerable:!0});return r};var wr=(e,t)=>()=>(t||e((t={exports:{}}).exports,t),t.exports);var hf=(e,t)=>{for(var n in t)Kl(e,n,{get:t[n],enumerable:!0,configurable:!0,set:(r)=>t[n]=()=>r})};var vf=(e,t)=>()=>(e&&(t=e(e=0)),t);var kt=wr((If)=>{var mn=Symbol.for("react.element"),yf=Symbol.for("react.portal"),gf=Symbol.for("react.fragment"),kf=Symbol.for("react.strict_mode"),wf=Symbol.for("react.profiler"),Sf=Symbol.for("react.provider"),xf=Symbol.for("react.context"),Cf=Symbol.for("react.forward_ref"),Ef=Symbol.for("react.suspense"),Nf=Symbol.for("react.memo"),_f=Symbol.for("react.lazy"),yu=Symbol.iterator;function Pf(e){if(e===null||typeof e!=="object")return null;return e=yu&&e[yu]||e["@@iterator"],typeof e==="function"?e:null}var wu={isMounted:function(){return!1},enqueueForceUpdate:function(){},enqueueReplaceState:function(){},enqueueSetState:function(){}},Su=Object.assign,xu={};function Mt(e,t,n){this.props=e,this.context=t,this.refs=xu,this.updater=n||wu}Mt.prototype.isReactComponent={};Mt.prototype.setState=function(e,t){if(typeof e!=="object"&&typeof e!=="function"&&e!=null)throw Error("setState(...): takes an object of state variables to update or a function which returns an object of state variables.");this.updater.enqueueSetState(this,e,t,"setState")};Mt.prototype.forceUpdate=function(e){this.updater.enqueueForceUpdate(this,e,"forceUpdate")};function Cu(){}Cu.prototype=Mt.prototype;function Yl(e,t,n){this.props=e,this.context=t,this.refs=xu,this.updater=n||wu}var Gl=Yl.prototype=new Cu;Gl.constructor=Yl;Su(Gl,Mt.prototype);Gl.isPureReactComponent=!0;var gu=Array.isArray,Eu=Object.prototype.hasOwnProperty,Zl={current:null},Nu={key:!0,ref:!0,__self:!0,__source:!0};function _u(e,t,n){var r,l={},o=null,i=null;if(t!=null)for(r in t.ref!==void 0&&(i=t.ref),t.key!==void 0&&(o=""+t.key),t)Eu.call(t,r)&&!Nu.hasOwnProperty(r)&&(l[r]=t[r]);var u=arguments.length-2;if(u===1)l.children=n;else if(1<u){for(var a=Array(u),f=0;f<u;f++)a[f]=arguments[f+2];l.children=a}if(e&&e.defaultProps)for(r in u=e.defaultProps,u)l[r]===void 0&&(l[r]=u[r]);return{$$typeof:mn,type:e,key:o,ref:i,props:l,_owner:Zl.current}}function Tf(e,t){return{$$typeof:mn,type:e.type,key:t,ref:e.ref,props:e.props,_owner:e._owner}}function Jl(e){return typeof e==="object"&&e!==null&&e.$$typeof===mn}function zf(e){var t={"=":"=0",":":"=2"};return"$"+e.replace(/[=:]/g,function(n){return t[n]})}var ku=/\/+/g;function Xl(e,t){return typeof e==="object"&&e!==null&&e.key!=null?zf(""+e.key):t.toString(36)}function xr(e,t,n,r,l){var o=typeof e;if(o==="undefined"||o==="boolean")e=null;var i=!1;if(e===null)i=!0;else switch(o){case"string":case"number":i=!0;break;case"object":switch(e.$$typeof){case mn:case yf:i=!0}}if(i)return i=e,l=l(i),e=r===""?"."+Xl(i,0):r,gu(l)?(n="",e!=null&&(n=e.replace(ku,"$&/")+"/"),xr(l,t,n,"",function(f){return f})):l!=null&&(Jl(l)&&(l=Tf(l,n+(!l.key||i&&i.key===l.key?"":(""+l.key).replace(ku,"$&/")+"/")+e)),t.push(l)),1;if(i=0,r=r===""?".":r+":",gu(e))for(var u=0;u<e.length;u++){o=e[u];var a=r+Xl(o,u);i+=xr(o,t,n,a,l)}else if(a=Pf(e),typeof a==="function")for(e=a.call(e),u=0;!(o=e.next()).done;)o=o.value,a=r+Xl(o,u++),i+=xr(o,t,n,a,l);else if(o==="object")throw t=String(e),Error("Objects are not valid as a React child (found: "+(t==="[object Object]"?"object with keys {"+Object.keys(e).join(", ")+"}":t)+"). If you meant to render a collection of children, use an array instead.");return i}function Sr(e,t,n){if(e==null)return e;var r=[],l=0;return xr(e,r,"","",function(o){return t.call(n,o,l++)}),r}function Rf(e){if(e._status===-1){var t=e._result;t=t(),t.then(function(n){if(e._status===0||e._status===-1)e._status=1,e._result=n},function(n){if(e._status===0||e._status===-1)e._status=2,e._result=n}),e._status===-1&&(e._status=0,e._result=t)}if(e._status===1)return e._result.default;throw e._result}var le={current:null},Cr={transition:null},Lf={ReactCurrentDispatcher:le,ReactCurrentBatchConfig:Cr,ReactCurrentOwner:Zl};function Pu(){throw Error("act(...) is not supported in production builds of React.")}If.Children={map:Sr,forEach:function(e,t,n){Sr(e,function(){t.apply(this,arguments)},n)},count:function(e){var t=0;return Sr(e,function(){t++}),t},toArray:function(e){return Sr(e,function(t){return t})||[]},only:function(e){if(!Jl(e))throw Error("React.Children.only expected to receive a single React element child.");return e}};If.Component=Mt;If.Fragment=gf;If.Profiler=wf;If.PureComponent=Yl;If.StrictMode=kf;If.Suspense=Ef;If.__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED=Lf;If.act=Pu;If.cloneElement=function(e,t,n){if(e===null||e===void 0)throw Error("React.cloneElement(...): The argument must be a React element, but you passed "+e+".");var r=Su({},e.props),l=e.key,o=e.ref,i=e._owner;if(t!=null){if(t.ref!==void 0&&(o=t.ref,i=Zl.current),t.key!==void 0&&(l=""+t.key),e.type&&e.type.defaultProps)var u=e.type.defaultProps;for(a in t)Eu.call(t,a)&&!Nu.hasOwnProperty(a)&&(r[a]=t[a]===void 0&&u!==void 0?u[a]:t[a])}var a=arguments.length-2;if(a===1)r.children=n;else if(1<a){u=Array(a);for(var f=0;f<a;f++)u[f]=arguments[f+2];r.children=u}return{$$typeof:mn,type:e.type,key:l,ref:o,props:r,_owner:i}};If.createContext=function(e){return e={$$typeof:xf,_currentValue:e,_currentValue2:e,_threadCount:0,Provider:null,Consumer:null,_defaultValue:null,_globalName:null},e.Provider={$$typeof:Sf,_context:e},e.Consumer=e};If.createElement=_u;If.createFactory=function(e){var t=_u.bind(null,e);return t.type=e,t};If.createRef=function(){return{current:null}};If.forwardRef=function(e){return{$$typeof:Cf,render:e}};If.isValidElement=Jl;If.lazy=function(e){return{$$typeof:_f,_payload:{_status:-1,_result:e},_init:Rf}};If.memo=function(e,t){return{$$typeof:Nf,type:e,compare:t===void 0?null:t}};If.startTransition=function(e){var t=Cr.transition;Cr.transition={};try{e()}finally{Cr.transition=t}};If.unstable_act=Pu;If.useCallback=function(e,t){return le.current.useCallback(e,t)};If.useContext=function(e){return le.current.useContext(e)};If.useDebugValue=function(){};If.useDeferredValue=function(e){return le.current.useDeferredValue(e)};If.useEffect=function(e,t){return le.current.useEffect(e,t)};If.useId=function(){return le.current.useId()};If.useImperativeHandle=function(e,t,n){return le.current.useImperativeHandle(e,t,n)};If.useInsertionEffect=function(e,t){return le.current.useInsertionEffect(e,t)};If.useLayoutEffect=function(e,t){return le.current.useLayoutEffect(e,t)};If.useMemo=function(e,t){return le.current.useMemo(e,t)};If.useReducer=function(e,t,n){return le.current.useReducer(e,t,n)};If.useRef=function(e){return le.current.useRef(e)};If.useState=function(e){return le.current.useState(e)};If.useSyncExternalStore=function(e,t,n){return le.current.useSyncExternalStore(e,t,n)};If.useTransition=function(){return le.current.useTransition()};If.version="18.3.1"});var Ou=wr((vd)=>{function jl(e,t){var n=e.length;e.push(t);e:for(;0<n;){var r=n-1>>>1,l=e[r];if(0<Er(l,t))e[r]=t,e[n]=l,n=r;else break e}}function Ne(e){return e.length===0?null:e[0]}function Tr(e){if(e.length===0)return null;var t=e[0],n=e.pop();if(n!==t){e[0]=n;e:for(var r=0,l=e.length,o=l>>>1;r<o;){var i=2*(r+1)-1,u=e[i],a=i+1,f=e[a];if(0>Er(u,n))a<l&&0>Er(f,u)?(e[r]=f,e[a]=n,r=a):(e[r]=u,e[i]=n,r=i);else if(a<l&&0>Er(f,n))e[r]=f,e[a]=n,r=a;else break e}}return t}function Er(e,t){var n=e.sortIndex-t.sortIndex;return n!==0?n:e.id-t.id}if(typeof performance==="object"&&typeof performance.now==="function")bl=performance,vd.unstable_now=function(){return bl.now()};else Nr=Date,eo=Nr.now(),vd.unstable_now=function(){return Nr.now()-eo};var bl,Nr,eo,De=[],qe=[],hd=1,ge=null,b=3,zr=!1,wt=!1,vn=!1,zu=typeof setTimeout==="function"?setTimeout:null,Ru=typeof clearTimeout==="function"?clearTimeout:null,Tu=typeof setImmediate<"u"?setImmediate:null;typeof navigator<"u"&&navigator.scheduling!==void 0&&navigator.scheduling.isInputPending!==void 0&&navigator.scheduling.isInputPending.bind(navigator.scheduling);function to(e){for(var t=Ne(qe);t!==null;){if(t.callback===null)Tr(qe);else if(t.startTime<=e)Tr(qe),t.sortIndex=t.expirationTime,jl(De,t);else break;t=Ne(qe)}}function ro(e){if(vn=!1,to(e),!wt)if(Ne(De)!==null)wt=!0,oo(lo);else{var t=Ne(qe);t!==null&&io(ro,t.startTime-e)}}function lo(e,t){wt=!1,vn&&(vn=!1,Ru(yn),yn=-1),zr=!0;var n=b;try{to(t);for(ge=Ne(De);ge!==null&&(!(ge.expirationTime>t)||e&&!Du());){var r=ge.callback;if(typeof r==="function"){ge.callback=null,b=ge.priorityLevel;var l=r(ge.expirationTime<=t);t=vd.unstable_now(),typeof l==="function"?ge.callback=l:ge===Ne(De)&&Tr(De),to(t)}else Tr(De);ge=Ne(De)}if(ge!==null)var o=!0;else{var i=Ne(qe);i!==null&&io(ro,i.startTime-t),o=!1}return o}finally{ge=null,b=n,zr=!1}}var Rr=!1,_r=null,yn=-1,Lu=5,Iu=-1;function Du(){return vd.unstable_now()-Iu<Lu?!1:!0}function ql(){if(_r!==null){var e=vd.unstable_now();Iu=e;var t=!0;try{t=_r(!0,e)}finally{t?hn():(Rr=!1,_r=null)}}else Rr=!1}var hn;if(typeof Tu==="function")hn=function(){Tu(ql)};else if(typeof MessageChannel<"u")Pr=new MessageChannel,no=Pr.port2,Pr.port1.onmessage=ql,hn=function(){no.postMessage(null)};else hn=function(){zu(ql,0)};var Pr,no;function oo(e){_r=e,Rr||(Rr=!0,hn())}function io(e,t){yn=zu(function(){e(vd.unstable_now())},t)}vd.unstable_IdlePriority=5;vd.unstable_ImmediatePriority=1;vd.unstable_LowPriority=4;vd.unstable_NormalPriority=3;vd.unstable_Profiling=null;vd.unstable_UserBlockingPriority=2;vd.unstable_cancelCallback=function(e){e.callback=null};vd.unstable_continueExecution=function(){wt||zr||(wt=!0,oo(lo))};vd.unstable_forceFrameRate=function(e){0>e||125<e?console.error("forceFrameRate takes a positive int between 0 and 125, forcing frame rates higher than 125 fps is not supported"):Lu=0<e?Math.floor(1000/e):5};vd.unstable_getCurrentPriorityLevel=function(){return b};vd.unstable_getFirstCallbackNode=function(){return Ne(De)};vd.unstable_next=function(e){switch(b){case 1:case 2:case 3:var t=3;break;default:t=b}var n=b;b=t;try{return e()}finally{b=n}};vd.unstable_pauseExecution=function(){};vd.unstable_requestPaint=function(){};vd.unstable_runWithPriority=function(e,t){switch(e){case 1:case 2:case 3:case 4:case 5:break;default:e=3}var n=b;b=e;try{return t()}finally{b=n}};vd.unstable_scheduleCallback=function(e,t,n){var r=vd.unstable_now();switch(typeof n==="object"&&n!==null?(n=n.delay,n=typeof n==="number"&&0<n?r+n:r):n=r,e){case 1:var l=-1;break;case 2:l=250;break;case 5:l=1073741823;break;case 4:l=1e4;break;default:l=5000}return l=n+l,e={id:hd++,callback:t,priorityLevel:e,startTime:n,expirationTime:l,sortIndex:-1},n>r?(e.sortIndex=n,jl(qe,e),Ne(De)===null&&e===Ne(qe)&&(vn?(Ru(yn),yn=-1):vn=!0,io(ro,n-r))):(e.sortIndex=l,jl(De,e),wt||zr||(wt=!0,oo(lo))),e};vd.unstable_shouldYield=Du;vd.unstable_wrapCallback=function(e){var t=b;return function(){var n=b;b=t;try{return e.apply(this,arguments)}finally{b=n}}}});var pu={};hf(pu,{version:()=>Gc,unstable_renderSubtreeIntoContainer:()=>Yc,unstable_batchedUpdates:()=>Xc,unmountComponentAtNode:()=>Kc,render:()=>Qc,hydrateRoot:()=>Wc,hydrate:()=>Bc,flushSync:()=>Hc,findDOMNode:()=>Vc,createRoot:()=>$c,createPortal:()=>Ac,__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED:()=>Uc});function y(e){for(var t="https://reactjs.org/docs/error-decoder.html?invariant="+e,n=1;n<arguments.length;n++)t+="&args[]="+encodeURIComponent(arguments[n]);return"Minified React error #"+e+"; visit "+t+" for the full message or use the non-minified dev environment for full errors and additional helpful warnings."}function Ot(e,t){ln(e,t),ln(e+"Capture",t)}function ln(e,t){Bn[e]=t;for(e=0;e<t.length;e++)Va.add(t[e])}function Md(e){if(zo.call(Mu,e))return!0;if(zo.call(Fu,e))return!1;if(Fd.test(e))return Mu[e]=!0;return Fu[e]=!0,!1}function Ud(e,t,n,r){if(n!==null&&n.type===0)return!1;switch(typeof t){case"function":case"symbol":return!0;case"boolean":if(r)return!1;if(n!==null)return!n.acceptsBooleans;return e=e.toLowerCase().slice(0,5),e!=="data-"&&e!=="aria-";default:return!1}}function Ad(e,t,n,r){if(t===null||typeof t>"u"||Ud(e,t,n,r))return!0;if(r)return!1;if(n!==null)switch(n.type){case 3:return!t;case 4:return t===!1;case 5:return isNaN(t);case 6:return isNaN(t)||1>t}return!1}function ue(e,t,n,r,l,o,i){this.acceptsBooleans=t===2||t===3||t===4,this.attributeName=r,this.attributeNamespace=l,this.mustUseProperty=n,this.propertyName=e,this.type=t,this.sanitizeURL=o,this.removeEmptyString=i}function Ei(e){return e[1].toUpperCase()}function Ni(e,t,n,r){var l=j.hasOwnProperty(t)?j[t]:null;if(l!==null?l.type!==0:r||!(2<t.length)||t[0]!=="o"&&t[0]!=="O"||t[1]!=="n"&&t[1]!=="N")Ad(t,n,l,r)&&(n=null),r||l===null?Md(t)&&(n===null?e.removeAttribute(t):e.setAttribute(t,""+n)):l.mustUseProperty?e[l.propertyName]=n===null?l.type===3?!1:"":n:(t=l.attributeName,r=l.attributeNamespace,n===null?e.removeAttribute(t):(l=l.type,n=l===3||l===4&&n===!0?"":""+n,r?e.setAttributeNS(r,t,n):e.setAttribute(t,n)))}function gn(e){if(e===null||typeof e!=="object")return null;return e=Uu&&e[Uu]||e["@@iterator"],typeof e==="function"?e:null}function Nn(e){if(uo===void 0)try{throw Error()}catch(n){var t=n.stack.trim().match(/\n( *(at )?)/);uo=t&&t[1]||""}return`
`+uo+e}function so(e,t){if(!e||ao)return"";ao=!0;var n=Error.prepareStackTrace;Error.prepareStackTrace=void 0;try{if(t)if(t=function(){throw Error()},Object.defineProperty(t.prototype,"props",{set:function(){throw Error()}}),typeof Reflect==="object"&&Reflect.construct){try{Reflect.construct(t,[])}catch(f){var r=f}Reflect.construct(e,[],t)}else{try{t.call()}catch(f){r=f}e.call(t.prototype)}else{try{throw Error()}catch(f){r=f}e()}}catch(f){if(f&&r&&typeof f.stack==="string"){for(var l=f.stack.split(`
`),o=r.stack.split(`
`),i=l.length-1,u=o.length-1;1<=i&&0<=u&&l[i]!==o[u];)u--;for(;1<=i&&0<=u;i--,u--)if(l[i]!==o[u]){if(i!==1||u!==1)do if(i--,u--,0>u||l[i]!==o[u]){var a=`
`+l[i].replace(" at new "," at ");return e.displayName&&a.includes("<anonymous>")&&(a=a.replace("<anonymous>",e.displayName)),a}while(1<=i&&0<=u);break}}}finally{ao=!1,Error.prepareStackTrace=n}return(e=e?e.displayName||e.name:"")?Nn(e):""}function $d(e){switch(e.tag){case 5:return Nn(e.type);case 16:return Nn("Lazy");case 13:return Nn("Suspense");case 19:return Nn("SuspenseList");case 0:case 2:case 15:return e=so(e.type,!1),e;case 11:return e=so(e.type.render,!1),e;case 1:return e=so(e.type,!0),e;default:return""}}function Do(e){if(e==null)return null;if(typeof e==="function")return e.displayName||e.name||null;if(typeof e==="string")return e;switch(e){case Ht:return"Fragment";case Vt:return"Portal";case Ro:return"Profiler";case _i:return"StrictMode";case Lo:return"Suspense";case Io:return"SuspenseList"}if(typeof e==="object")switch(e.$$typeof){case Ba:return(e.displayName||"Context")+".Consumer";case Ha:return(e._context.displayName||"Context")+".Provider";case Pi:var t=e.render;return e=e.displayName,e||(e=t.displayName||t.name||"",e=e!==""?"ForwardRef("+e+")":"ForwardRef"),e;case Ti:return t=e.displayName||null,t!==null?t:Do(e.type)||"Memo";case be:t=e._payload,e=e._init;try{return Do(e(t))}catch(n){}}return null}function Vd(e){var t=e.type;switch(e.tag){case 24:return"Cache";case 9:return(t.displayName||"Context")+".Consumer";case 10:return(t._context.displayName||"Context")+".Provider";case 18:return"DehydratedFragment";case 11:return e=t.render,e=e.displayName||e.name||"",t.displayName||(e!==""?"ForwardRef("+e+")":"ForwardRef");case 7:return"Fragment";case 5:return t;case 4:return"Portal";case 3:return"Root";case 6:return"Text";case 16:return Do(t);case 8:return t===_i?"StrictMode":"Mode";case 22:return"Offscreen";case 12:return"Profiler";case 21:return"Scope";case 13:return"Suspense";case 19:return"SuspenseList";case 25:return"TracingMarker";case 1:case 0:case 17:case 2:case 14:case 15:if(typeof t==="function")return t.displayName||t.name||null;if(typeof t==="string")return t}return null}function pt(e){switch(typeof e){case"boolean":case"number":case"string":case"undefined":return e;case"object":return e;default:return""}}function Qa(e){var t=e.type;return(e=e.nodeName)&&e.toLowerCase()==="input"&&(t==="checkbox"||t==="radio")}function Hd(e){var t=Qa(e)?"checked":"value",n=Object.getOwnPropertyDescriptor(e.constructor.prototype,t),r=""+e[t];if(!e.hasOwnProperty(t)&&typeof n<"u"&&typeof n.get==="function"&&typeof n.set==="function"){var{get:l,set:o}=n;return Object.defineProperty(e,t,{configurable:!0,get:function(){return l.call(this)},set:function(i){r=""+i,o.call(this,i)}}),Object.defineProperty(e,t,{enumerable:n.enumerable}),{getValue:function(){return r},setValue:function(i){r=""+i},stopTracking:function(){e._valueTracker=null,delete e[t]}}}}function Ir(e){e._valueTracker||(e._valueTracker=Hd(e))}function Ka(e){if(!e)return!1;var t=e._valueTracker;if(!t)return!0;var n=t.getValue(),r="";return e&&(r=Qa(e)?e.checked?"true":"false":e.value),e=r,e!==n?(t.setValue(e),!0):!1}function rl(e){if(e=e||(typeof document<"u"?document:void 0),typeof e>"u")return null;try{return e.activeElement||e.body}catch(t){return e.body}}function Oo(e,t){var n=t.checked;return V({},t,{defaultChecked:void 0,defaultValue:void 0,value:void 0,checked:n!=null?n:e._wrapperState.initialChecked})}function Au(e,t){var n=t.defaultValue==null?"":t.defaultValue,r=t.checked!=null?t.checked:t.defaultChecked;n=pt(t.value!=null?t.value:n),e._wrapperState={initialChecked:r,initialValue:n,controlled:t.type==="checkbox"||t.type==="radio"?t.checked!=null:t.value!=null}}function Xa(e,t){t=t.checked,t!=null&&Ni(e,"checked",t,!1)}function Fo(e,t){Xa(e,t);var n=pt(t.value),r=t.type;if(n!=null)if(r==="number"){if(n===0&&e.value===""||e.value!=n)e.value=""+n}else e.value!==""+n&&(e.value=""+n);else if(r==="submit"||r==="reset"){e.removeAttribute("value");return}t.hasOwnProperty("value")?Mo(e,t.type,n):t.hasOwnProperty("defaultValue")&&Mo(e,t.type,pt(t.defaultValue)),t.checked==null&&t.defaultChecked!=null&&(e.defaultChecked=!!t.defaultChecked)}function $u(e,t,n){if(t.hasOwnProperty("value")||t.hasOwnProperty("defaultValue")){var r=t.type;if(!(r!=="submit"&&r!=="reset"||t.value!==void 0&&t.value!==null))return;t=""+e._wrapperState.initialValue,n||t===e.value||(e.value=t),e.defaultValue=t}n=e.name,n!==""&&(e.name=""),e.defaultChecked=!!e._wrapperState.initialChecked,n!==""&&(e.name=n)}function Mo(e,t,n){if(t!=="number"||rl(e.ownerDocument)!==e)n==null?e.defaultValue=""+e._wrapperState.initialValue:e.defaultValue!==""+n&&(e.defaultValue=""+n)}function jt(e,t,n,r){if(e=e.options,t){t={};for(var l=0;l<n.length;l++)t["$"+n[l]]=!0;for(n=0;n<e.length;n++)l=t.hasOwnProperty("$"+e[n].value),e[n].selected!==l&&(e[n].selected=l),l&&r&&(e[n].defaultSelected=!0)}else{n=""+pt(n),t=null;for(l=0;l<e.length;l++){if(e[l].value===n){e[l].selected=!0,r&&(e[l].defaultSelected=!0);return}t!==null||e[l].disabled||(t=e[l])}t!==null&&(t.selected=!0)}}function Uo(e,t){if(t.dangerouslySetInnerHTML!=null)throw Error(y(91));return V({},t,{value:void 0,defaultValue:void 0,children:""+e._wrapperState.initialValue})}function Vu(e,t){var n=t.value;if(n==null){if(n=t.children,t=t.defaultValue,n!=null){if(t!=null)throw Error(y(92));if(_n(n)){if(1<n.length)throw Error(y(93));n=n[0]}t=n}t==null&&(t=""),n=t}e._wrapperState={initialValue:pt(n)}}function Ya(e,t){var n=pt(t.value),r=pt(t.defaultValue);n!=null&&(n=""+n,n!==e.value&&(e.value=n),t.defaultValue==null&&e.defaultValue!==n&&(e.defaultValue=n)),r!=null&&(e.defaultValue=""+r)}function Hu(e){var t=e.textContent;t===e._wrapperState.initialValue&&t!==""&&t!==null&&(e.value=t)}function Ga(e){switch(e){case"svg":return"http://www.w3.org/2000/svg";case"math":return"http://www.w3.org/1998/Math/MathML";default:return"http://www.w3.org/1999/xhtml"}}function Ao(e,t){return e==null||e==="http://www.w3.org/1999/xhtml"?Ga(t):e==="http://www.w3.org/2000/svg"&&t==="foreignObject"?"http://www.w3.org/1999/xhtml":e}function Wn(e,t){if(t){var n=e.firstChild;if(n&&n===e.lastChild&&n.nodeType===3){n.nodeValue=t;return}}e.textContent=t}function Ja(e,t,n){return t==null||typeof t==="boolean"||t===""?"":n||typeof t!=="number"||t===0||Dn.hasOwnProperty(e)&&Dn[e]?(""+t).trim():t+"px"}function qa(e,t){e=e.style;for(var n in t)if(t.hasOwnProperty(n)){var r=n.indexOf("--")===0,l=Ja(n,t[n],r);n==="float"&&(n="cssFloat"),r?e.setProperty(n,l):e[n]=l}}function $o(e,t){if(t){if(Wd[e]&&(t.children!=null||t.dangerouslySetInnerHTML!=null))throw Error(y(137,e));if(t.dangerouslySetInnerHTML!=null){if(t.children!=null)throw Error(y(60));if(typeof t.dangerouslySetInnerHTML!=="object"||!("__html"in t.dangerouslySetInnerHTML))throw Error(y(61))}if(t.style!=null&&typeof t.style!=="object")throw Error(y(62))}}function Vo(e,t){if(e.indexOf("-")===-1)return typeof t.is==="string";switch(e){case"annotation-xml":case"color-profile":case"font-face":case"font-face-src":case"font-face-uri":case"font-face-format":case"font-face-name":case"missing-glyph":return!1;default:return!0}}function zi(e){return e=e.target||e.srcElement||window,e.correspondingUseElement&&(e=e.correspondingUseElement),e.nodeType===3?e.parentNode:e}function Bu(e){if(e=ur(e)){if(typeof Bo!=="function")throw Error(y(280));var t=e.stateNode;t&&(t=Ll(t),Bo(e.stateNode,e.type,t))}}function ja(e){bt?en?en.push(e):en=[e]:bt=e}function ba(){if(bt){var e=bt,t=en;if(en=bt=null,Bu(e),t)for(e=0;e<t.length;e++)Bu(t[e])}}function es(e,t){return e(t)}function ts(){}function ns(e,t,n){if(co)return e(t,n);co=!0;try{return es(e,t,n)}finally{if(co=!1,bt!==null||en!==null)ts(),ba()}}function Qn(e,t){var n=e.stateNode;if(n===null)return null;var r=Ll(n);if(r===null)return null;n=r[t];e:switch(t){case"onClick":case"onClickCapture":case"onDoubleClick":case"onDoubleClickCapture":case"onMouseDown":case"onMouseDownCapture":case"onMouseMove":case"onMouseMoveCapture":case"onMouseUp":case"onMouseUpCapture":case"onMouseEnter":(r=!r.disabled)||(e=e.type,r=!(e==="button"||e==="input"||e==="select"||e==="textarea")),e=!r;break e;default:e=!1}if(e)return null;if(n&&typeof n!=="function")throw Error(y(231,t,typeof n));return n}function Qd(e,t,n,r,l,o,i,u,a){var f=Array.prototype.slice.call(arguments,3);try{t.apply(n,f)}catch(p){this.onError(p)}}function Xd(e,t,n,r,l,o,i,u,a){On=!1,ll=null,Qd.apply(Kd,arguments)}function Yd(e,t,n,r,l,o,i,u,a){if(Xd.apply(this,arguments),On){if(On){var f=ll;On=!1,ll=null}else throw Error(y(198));ol||(ol=!0,Qo=f)}}function Ft(e){var t=e,n=e;if(e.alternate)for(;t.return;)t=t.return;else{e=t;do t=e,(t.flags&4098)!==0&&(n=t.return),e=t.return;while(e)}return t.tag===3?n:null}function rs(e){if(e.tag===13){var t=e.memoizedState;if(t===null&&(e=e.alternate,e!==null&&(t=e.memoizedState)),t!==null)return t.dehydrated}return null}function Wu(e){if(Ft(e)!==e)throw Error(y(188))}function Gd(e){var t=e.alternate;if(!t){if(t=Ft(e),t===null)throw Error(y(188));return t!==e?null:e}for(var n=e,r=t;;){var l=n.return;if(l===null)break;var o=l.alternate;if(o===null){if(r=l.return,r!==null){n=r;continue}break}if(l.child===o.child){for(o=l.child;o;){if(o===n)return Wu(l),e;if(o===r)return Wu(l),t;o=o.sibling}throw Error(y(188))}if(n.return!==r.return)n=l,r=o;else{for(var i=!1,u=l.child;u;){if(u===n){i=!0,n=l,r=o;break}if(u===r){i=!0,r=l,n=o;break}u=u.sibling}if(!i){for(u=o.child;u;){if(u===n){i=!0,n=o,r=l;break}if(u===r){i=!0,r=o,n=l;break}u=u.sibling}if(!i)throw Error(y(189))}}if(n.alternate!==r)throw Error(y(190))}if(n.tag!==3)throw Error(y(188));return n.stateNode.current===n?e:t}function ls(e){return e=Gd(e),e!==null?os(e):null}function os(e){if(e.tag===5||e.tag===6)return e;for(e=e.child;e!==null;){var t=os(e);if(t!==null)return t;e=e.sibling}return null}function bd(e){if(Ue&&typeof Ue.onCommitFiberRoot==="function")try{Ue.onCommitFiberRoot(Pl,e,void 0,(e.current.flags&128)===128)}catch(t){}}function np(e){return e>>>=0,e===0?32:31-(ep(e)/tp|0)|0}function Pn(e){switch(e&-e){case 1:return 1;case 2:return 2;case 4:return 4;case 8:return 8;case 16:return 16;case 32:return 32;case 64:case 128:case 256:case 512:case 1024:case 2048:case 4096:case 8192:case 16384:case 32768:case 65536:case 131072:case 262144:case 524288:case 1048576:case 2097152:return e&4194240;case 4194304:case 8388608:case 16777216:case 33554432:case 67108864:return e&130023424;case 134217728:return 134217728;case 268435456:return 268435456;case 536870912:return 536870912;case 1073741824:return 1073741824;default:return e}}function ul(e,t){var n=e.pendingLanes;if(n===0)return 0;var r=0,l=e.suspendedLanes,o=e.pingedLanes,i=n&268435455;if(i!==0){var u=i&~l;u!==0?r=Pn(u):(o&=i,o!==0&&(r=Pn(o)))}else i=n&~l,i!==0?r=Pn(i):o!==0&&(r=Pn(o));if(r===0)return 0;if(t!==0&&t!==r&&(t&l)===0&&(l=r&-r,o=t&-t,l>=o||l===16&&(o&4194240)!==0))return t;if((r&4)!==0&&(r|=n&16),t=e.entangledLanes,t!==0)for(e=e.entanglements,t&=r;0<t;)n=31-Re(t),l=1<<n,r|=e[n],t&=~l;return r}function rp(e,t){switch(e){case 1:case 2:case 4:return t+250;case 8:case 16:case 32:case 64:case 128:case 256:case 512:case 1024:case 2048:case 4096:case 8192:case 16384:case 32768:case 65536:case 131072:case 262144:case 524288:case 1048576:case 2097152:return t+5000;case 4194304:case 8388608:case 16777216:case 33554432:case 67108864:return-1;case 134217728:case 268435456:case 536870912:case 1073741824:return-1;default:return-1}}function lp(e,t){for(var{suspendedLanes:n,pingedLanes:r,expirationTimes:l,pendingLanes:o}=e;0<o;){var i=31-Re(o),u=1<<i,a=l[i];if(a===-1){if((u&n)===0||(u&r)!==0)l[i]=rp(u,t)}else a<=t&&(e.expiredLanes|=u);o&=~u}}function Ko(e){return e=e.pendingLanes&-1073741825,e!==0?e:e&1073741824?1073741824:0}function ss(){var e=Or;return Or<<=1,(Or&4194240)===0&&(Or=64),e}function fo(e){for(var t=[],n=0;31>n;n++)t.push(e);return t}function or(e,t,n){e.pendingLanes|=t,t!==536870912&&(e.suspendedLanes=0,e.pingedLanes=0),e=e.eventTimes,t=31-Re(t),e[t]=n}function op(e,t){var n=e.pendingLanes&~t;e.pendingLanes=t,e.suspendedLanes=0,e.pingedLanes=0,e.expiredLanes&=t,e.mutableReadLanes&=t,e.entangledLanes&=t,t=e.entanglements;var r=e.eventTimes;for(e=e.expirationTimes;0<n;){var l=31-Re(n),o=1<<l;t[l]=0,r[l]=-1,e[l]=-1,n&=~o}}function Li(e,t){var n=e.entangledLanes|=t;for(e=e.entanglements;n;){var r=31-Re(n),l=1<<r;l&t|e[r]&t&&(e[r]|=t),n&=~l}}function cs(e){return e&=-e,1<e?4<e?(e&268435455)!==0?16:536870912:4:1}function Ku(e,t){switch(e){case"focusin":case"focusout":ot=null;break;case"dragenter":case"dragleave":it=null;break;case"mouseover":case"mouseout":ut=null;break;case"pointerover":case"pointerout":Kn.delete(t.pointerId);break;case"gotpointercapture":case"lostpointercapture":Xn.delete(t.pointerId)}}function kn(e,t,n,r,l,o){if(e===null||e.nativeEvent!==o)return e={blockedOn:t,domEventName:n,eventSystemFlags:r,nativeEvent:o,targetContainers:[l]},t!==null&&(t=ur(t),t!==null&&Ii(t)),e;return e.eventSystemFlags|=r,t=e.targetContainers,l!==null&&t.indexOf(l)===-1&&t.push(l),e}function up(e,t,n,r,l){switch(t){case"focusin":return ot=kn(ot,e,t,n,r,l),!0;case"dragenter":return it=kn(it,e,t,n,r,l),!0;case"mouseover":return ut=kn(ut,e,t,n,r,l),!0;case"pointerover":var o=l.pointerId;return Kn.set(o,kn(Kn.get(o)||null,e,t,n,r,l)),!0;case"gotpointercapture":return o=l.pointerId,Xn.set(o,kn(Xn.get(o)||null,e,t,n,r,l)),!0}return!1}function hs(e){var t=Et(e.target);if(t!==null){var n=Ft(t);if(n!==null){if(t=n.tag,t===13){if(t=rs(n),t!==null){e.blockedOn=t,ms(e.priority,function(){ds(n)});return}}else if(t===3&&n.stateNode.current.memoizedState.isDehydrated){e.blockedOn=n.tag===3?n.stateNode.containerInfo:null;return}}}e.blockedOn=null}function Xr(e){if(e.blockedOn!==null)return!1;for(var t=e.targetContainers;0<t.length;){var n=Yo(e.domEventName,e.eventSystemFlags,t[0],e.nativeEvent);if(n===null){n=e.nativeEvent;var r=new n.constructor(n.type,n);Ho=r,n.target.dispatchEvent(r),Ho=null}else return t=ur(n),t!==null&&Ii(t),e.blockedOn=n,!1;t.shift()}return!0}function Xu(e,t,n){Xr(e)&&n.delete(t)}function ap(){Xo=!1,ot!==null&&Xr(ot)&&(ot=null),it!==null&&Xr(it)&&(it=null),ut!==null&&Xr(ut)&&(ut=null),Kn.forEach(Xu),Xn.forEach(Xu)}function wn(e,t){e.blockedOn===t&&(e.blockedOn=null,Xo||(Xo=!0,M.unstable_scheduleCallback(M.unstable_NormalPriority,ap)))}function Yn(e){function t(l){return wn(l,e)}if(0<Mr.length){wn(Mr[0],e);for(var n=1;n<Mr.length;n++){var r=Mr[n];r.blockedOn===e&&(r.blockedOn=null)}}ot!==null&&wn(ot,e),it!==null&&wn(it,e),ut!==null&&wn(ut,e),Kn.forEach(t),Xn.forEach(t);for(n=0;n<tt.length;n++)r=tt[n],r.blockedOn===e&&(r.blockedOn=null);for(;0<tt.length&&(n=tt[0],n.blockedOn===null);)hs(n),n.blockedOn===null&&tt.shift()}function sp(e,t,n,r){var l=R,o=tn.transition;tn.transition=null;try{R=1,Di(e,t,n,r)}finally{R=l,tn.transition=o}}function cp(e,t,n,r){var l=R,o=tn.transition;tn.transition=null;try{R=4,Di(e,t,n,r)}finally{R=l,tn.transition=o}}function Di(e,t,n,r){if(al){var l=Yo(e,t,n,r);if(l===null)go(e,t,r,sl,n),Ku(e,r);else if(up(l,e,t,n,r))r.stopPropagation();else if(Ku(e,r),t&4&&-1<ip.indexOf(e)){for(;l!==null;){var o=ur(l);if(o!==null&&fs(o),o=Yo(e,t,n,r),o===null&&go(e,t,r,sl,n),o===l)break;l=o}l!==null&&r.stopPropagation()}else go(e,t,r,null,n)}}function Yo(e,t,n,r){if(sl=null,e=zi(r),e=Et(e),e!==null)if(t=Ft(e),t===null)e=null;else if(n=t.tag,n===13){if(e=rs(t),e!==null)return e;e=null}else if(n===3){if(t.stateNode.current.memoizedState.isDehydrated)return t.tag===3?t.stateNode.containerInfo:null;e=null}else t!==e&&(e=null);return sl=e,null}function vs(e){switch(e){case"cancel":case"click":case"close":case"contextmenu":case"copy":case"cut":case"auxclick":case"dblclick":case"dragend":case"dragstart":case"drop":case"focusin":case"focusout":case"input":case"invalid":case"keydown":case"keypress":case"keyup":case"mousedown":case"mouseup":case"paste":case"pause":case"play":case"pointercancel":case"pointerdown":case"pointerup":case"ratechange":case"reset":case"resize":case"seeked":case"submit":case"touchcancel":case"touchend":case"touchstart":case"volumechange":case"change":case"selectionchange":case"textInput":case"compositionstart":case"compositionend":case"compositionupdate":case"beforeblur":case"afterblur":case"beforeinput":case"blur":case"fullscreenchange":case"focus":case"hashchange":case"popstate":case"select":case"selectstart":return 1;case"drag":case"dragenter":case"dragexit":case"dragleave":case"dragover":case"mousemove":case"mouseout":case"mouseover":case"pointermove":case"pointerout":case"pointerover":case"scroll":case"toggle":case"touchmove":case"wheel":case"mouseenter":case"mouseleave":case"pointerenter":case"pointerleave":return 4;case"message":switch(qd()){case Ri:return 1;case us:return 4;case il:case jd:return 16;case as:return 536870912;default:return 16}default:return 16}}function ys(){if(Yr)return Yr;var e,t=Oi,n=t.length,r,l="value"in rt?rt.value:rt.textContent,o=l.length;for(e=0;e<n&&t[e]===l[e];e++);var i=n-e;for(r=1;r<=i&&t[n-r]===l[o-r];r++);return Yr=l.slice(e,1<r?1-r:void 0)}function Gr(e){var t=e.keyCode;return"charCode"in e?(e=e.charCode,e===0&&t===13&&(e=13)):e=t,e===10&&(e=13),32<=e||e===13?e:0}function Ur(){return!0}function Yu(){return!1}function ye(e){function t(n,r,l,o,i){this._reactName=n,this._targetInst=l,this.type=r,this.nativeEvent=o,this.target=i,this.currentTarget=null;for(var u in e)e.hasOwnProperty(u)&&(n=e[u],this[u]=n?n(o):o[u]);return this.isDefaultPrevented=(o.defaultPrevented!=null?o.defaultPrevented:o.returnValue===!1)?Ur:Yu,this.isPropagationStopped=Yu,this}return V(t.prototype,{preventDefault:function(){this.defaultPrevented=!0;var n=this.nativeEvent;n&&(n.preventDefault?n.preventDefault():typeof n.returnValue!=="unknown"&&(n.returnValue=!1),this.isDefaultPrevented=Ur)},stopPropagation:function(){var n=this.nativeEvent;n&&(n.stopPropagation?n.stopPropagation():typeof n.cancelBubble!=="unknown"&&(n.cancelBubble=!0),this.isPropagationStopped=Ur)},persist:function(){},isPersistent:Ur}),t}function Cp(e){var t=this.nativeEvent;return t.getModifierState?t.getModifierState(e):(e=xp[e])?!!t[e]:!1}function Mi(){return Cp}function ks(e,t){switch(e){case"keyup":return Dp.indexOf(t.keyCode)!==-1;case"keydown":return t.keyCode!==229;case"keypress":case"mousedown":case"focusout":return!0;default:return!1}}function ws(e){return e=e.detail,typeof e==="object"&&"data"in e?e.data:null}function Fp(e,t){switch(e){case"compositionend":return ws(t);case"keypress":if(t.which!==32)return null;return ju=!0,qu;case"textInput":return e=t.data,e===qu&&ju?null:e;default:return null}}function Mp(e,t){if(Bt)return e==="compositionend"||!Ui&&ks(e,t)?(e=ys(),Yr=Oi=rt=null,Bt=!1,e):null;switch(e){case"paste":return null;case"keypress":if(!(t.ctrlKey||t.altKey||t.metaKey)||t.ctrlKey&&t.altKey){if(t.char&&1<t.char.length)return t.char;if(t.which)return String.fromCharCode(t.which)}return null;case"compositionend":return gs&&t.locale!=="ko"?null:t.data;default:return null}}function bu(e){var t=e&&e.nodeName&&e.nodeName.toLowerCase();return t==="input"?!!Up[e.type]:t==="textarea"?!0:!1}function Ss(e,t,n,r){ja(r),t=cl(t,"onChange"),0<t.length&&(n=new Fi("onChange","change",null,n,r),e.push({event:n,listeners:t}))}function Ap(e){Is(e,0)}function zl(e){var t=Kt(e);if(Ka(t))return e}function $p(e,t){if(e==="change")return t}function ea(){Mn&&(Mn.detachEvent("onpropertychange",Cs),Gn=Mn=null)}function Cs(e){if(e.propertyName==="value"&&zl(Gn)){var t=[];Ss(t,Gn,e,zi(e)),ns(Ap,t)}}function Vp(e,t,n){e==="focusin"?(ea(),Mn=t,Gn=n,Mn.attachEvent("onpropertychange",Cs)):e==="focusout"&&ea()}function Hp(e){if(e==="selectionchange"||e==="keyup"||e==="keydown")return zl(Gn)}function Bp(e,t){if(e==="click")return zl(t)}function Wp(e,t){if(e==="input"||e==="change")return zl(t)}function Qp(e,t){return e===t&&(e!==0||1/e===1/t)||e!==e&&t!==t}function Zn(e,t){if(Ie(e,t))return!0;if(typeof e!=="object"||e===null||typeof t!=="object"||t===null)return!1;var n=Object.keys(e),r=Object.keys(t);if(n.length!==r.length)return!1;for(r=0;r<n.length;r++){var l=n[r];if(!zo.call(t,l)||!Ie(e[l],t[l]))return!1}return!0}function ta(e){for(;e&&e.firstChild;)e=e.firstChild;return e}function na(e,t){var n=ta(e);e=0;for(var r;n;){if(n.nodeType===3){if(r=e+n.textContent.length,e<=t&&r>=t)return{node:n,offset:t-e};e=r}e:{for(;n;){if(n.nextSibling){n=n.nextSibling;break e}n=n.parentNode}n=void 0}n=ta(n)}}function Es(e,t){return e&&t?e===t?!0:e&&e.nodeType===3?!1:t&&t.nodeType===3?Es(e,t.parentNode):("contains"in e)?e.contains(t):e.compareDocumentPosition?!!(e.compareDocumentPosition(t)&16):!1:!1}function Ns(){for(var e=window,t=rl();t instanceof e.HTMLIFrameElement;){try{var n=typeof t.contentWindow.location.href==="string"}catch(r){n=!1}if(n)e=t.contentWindow;else break;t=rl(e.document)}return t}function Ai(e){var t=e&&e.nodeName&&e.nodeName.toLowerCase();return t&&(t==="input"&&(e.type==="text"||e.type==="search"||e.type==="tel"||e.type==="url"||e.type==="password")||t==="textarea"||e.contentEditable==="true")}function Kp(e){var t=Ns(),n=e.focusedElem,r=e.selectionRange;if(t!==n&&n&&n.ownerDocument&&Es(n.ownerDocument.documentElement,n)){if(r!==null&&Ai(n)){if(t=r.start,e=r.end,e===void 0&&(e=t),"selectionStart"in n)n.selectionStart=t,n.selectionEnd=Math.min(e,n.value.length);else if(e=(t=n.ownerDocument||document)&&t.defaultView||window,e.getSelection){e=e.getSelection();var l=n.textContent.length,o=Math.min(r.start,l);r=r.end===void 0?o:Math.min(r.end,l),!e.extend&&o>r&&(l=r,r=o,o=l),l=na(n,o);var i=na(n,r);l&&i&&(e.rangeCount!==1||e.anchorNode!==l.node||e.anchorOffset!==l.offset||e.focusNode!==i.node||e.focusOffset!==i.offset)&&(t=t.createRange(),t.setStart(l.node,l.offset),e.removeAllRanges(),o>r?(e.addRange(t),e.extend(i.node,i.offset)):(t.setEnd(i.node,i.offset),e.addRange(t)))}}t=[];for(e=n;e=e.parentNode;)e.nodeType===1&&t.push({element:e,left:e.scrollLeft,top:e.scrollTop});typeof n.focus==="function"&&n.focus();for(n=0;n<t.length;n++)e=t[n],e.element.scrollLeft=e.left,e.element.scrollTop=e.top}}function ra(e,t,n){var r=n.window===n?n.document:n.nodeType===9?n:n.ownerDocument;Zo||Wt==null||Wt!==rl(r)||(r=Wt,("selectionStart"in r)&&Ai(r)?r={start:r.selectionStart,end:r.selectionEnd}:(r=(r.ownerDocument&&r.ownerDocument.defaultView||window).getSelection(),r={anchorNode:r.anchorNode,anchorOffset:r.anchorOffset,focusNode:r.focusNode,focusOffset:r.focusOffset}),Un&&Zn(Un,r)||(Un=r,r=cl(Go,"onSelect"),0<r.length&&(t=new Fi("onSelect","select",null,t,n),e.push({event:t,listeners:r}),t.target=Wt)))}function Ar(e,t){var n={};return n[e.toLowerCase()]=t.toLowerCase(),n["Webkit"+e]="webkit"+t,n["Moz"+e]="moz"+t,n}function Rl(e){if(vo[e])return vo[e];if(!Qt[e])return e;var t=Qt[e],n;for(n in t)if(t.hasOwnProperty(n)&&n in _s)return vo[e]=t[n];return e}function ht(e,t){Ls.set(e,t),Ot(t,[e])}function oa(e,t,n){var r=e.type||"unknown-event";e.currentTarget=n,Yd(r,t,void 0,e),e.currentTarget=null}function Is(e,t){t=(t&4)!==0;for(var n=0;n<e.length;n++){var r=e[n],l=r.event;r=r.listeners;e:{var o=void 0;if(t)for(var i=r.length-1;0<=i;i--){var u=r[i],a=u.instance,f=u.currentTarget;if(u=u.listener,a!==o&&l.isPropagationStopped())break e;oa(l,u,f),o=a}else for(i=0;i<r.length;i++){if(u=r[i],a=u.instance,f=u.currentTarget,u=u.listener,a!==o&&l.isPropagationStopped())break e;oa(l,u,f),o=a}}}if(ol)throw e=Qo,ol=!1,Qo=null,e}function I(e,t){var n=t[ni];n===void 0&&(n=t[ni]=new Set);var r=e+"__bubble";n.has(r)||(Ds(t,e,2,!1),n.add(r))}function yo(e,t,n){var r=0;t&&(r|=4),Ds(n,e,r,t)}function Jn(e){if(!e[$r]){e[$r]=!0,Va.forEach(function(n){n!=="selectionchange"&&(Yp.has(n)||yo(n,!1,e),yo(n,!0,e))});var t=e.nodeType===9?e:e.ownerDocument;t===null||t[$r]||(t[$r]=!0,yo("selectionchange",!1,t))}}function Ds(e,t,n,r){switch(vs(t)){case 1:var l=sp;break;case 4:l=cp;break;default:l=Di}n=l.bind(null,t,n,e),l=void 0,!Wo||t!=="touchstart"&&t!=="touchmove"&&t!=="wheel"||(l=!0),r?l!==void 0?e.addEventListener(t,n,{capture:!0,passive:l}):e.addEventListener(t,n,!0):l!==void 0?e.addEventListener(t,n,{passive:l}):e.addEventListener(t,n,!1)}function go(e,t,n,r,l){var o=r;if((t&1)===0&&(t&2)===0&&r!==null)e:for(;;){if(r===null)return;var i=r.tag;if(i===3||i===4){var u=r.stateNode.containerInfo;if(u===l||u.nodeType===8&&u.parentNode===l)break;if(i===4)for(i=r.return;i!==null;){var a=i.tag;if(a===3||a===4){if(a=i.stateNode.containerInfo,a===l||a.nodeType===8&&a.parentNode===l)return}i=i.return}for(;u!==null;){if(i=Et(u),i===null)return;if(a=i.tag,a===5||a===6){r=o=i;continue e}u=u.parentNode}}r=r.return}ns(function(){var f=o,p=zi(n),h=[];e:{var m=Ls.get(e);if(m!==void 0){var g=Fi,k=e;switch(e){case"keypress":if(Gr(n)===0)break e;case"keydown":case"keyup":g=Np;break;case"focusin":k="focus",g=ho;break;case"focusout":k="blur",g=ho;break;case"beforeblur":case"afterblur":g=ho;break;case"click":if(n.button===2)break e;case"auxclick":case"dblclick":case"mousedown":case"mousemove":case"mouseup":case"mouseout":case"mouseover":case"contextmenu":g=Gu;break;case"drag":case"dragend":case"dragenter":case"dragexit":case"dragleave":case"dragover":case"dragstart":case"drop":g=pp;break;case"touchcancel":case"touchend":case"touchmove":case"touchstart":g=Tp;break;case Ps:case Ts:case zs:g=vp;break;case Rs:g=Rp;break;case"scroll":g=fp;break;case"wheel":g=Ip;break;case"copy":case"cut":case"paste":g=gp;break;case"gotpointercapture":case"lostpointercapture":case"pointercancel":case"pointerdown":case"pointermove":case"pointerout":case"pointerover":case"pointerup":g=Ju}var S=(t&4)!==0,O=!S&&e==="scroll",c=S?m!==null?m+"Capture":null:m;S=[];for(var s=f,d;s!==null;){d=s;var v=d.stateNode;if(d.tag===5&&v!==null&&(d=v,c!==null&&(v=Qn(s,c),v!=null&&S.push(qn(s,v,d)))),O)break;s=s.return}0<S.length&&(m=new g(m,k,null,n,p),h.push({event:m,listeners:S}))}}if((t&7)===0){e:{if(m=e==="mouseover"||e==="pointerover",g=e==="mouseout"||e==="pointerout",m&&n!==Ho&&(k=n.relatedTarget||n.fromElement)&&(Et(k)||k[Ye]))break e;if(g||m){if(m=p.window===p?p:(m=p.ownerDocument)?m.defaultView||m.parentWindow:window,g){if(k=n.relatedTarget||n.toElement,g=f,k=k?Et(k):null,k!==null&&(O=Ft(k),k!==O||k.tag!==5&&k.tag!==6))k=null}else g=null,k=f;if(g!==k){if(S=Gu,v="onMouseLeave",c="onMouseEnter",s="mouse",e==="pointerout"||e==="pointerover")S=Ju,v="onPointerLeave",c="onPointerEnter",s="pointer";if(O=g==null?m:Kt(g),d=k==null?m:Kt(k),m=new S(v,s+"leave",g,n,p),m.target=O,m.relatedTarget=d,v=null,Et(p)===f&&(S=new S(c,s+"enter",k,n,p),S.target=d,S.relatedTarget=O,v=S),O=v,g&&k)t:{S=g,c=k,s=0;for(d=S;d;d=At(d))s++;d=0;for(v=c;v;v=At(v))d++;for(;0<s-d;)S=At(S),s--;for(;0<d-s;)c=At(c),d--;for(;s--;){if(S===c||c!==null&&S===c.alternate)break t;S=At(S),c=At(c)}S=null}else S=null;g!==null&&ia(h,m,g,S,!1),k!==null&&O!==null&&ia(h,O,k,S,!0)}}}e:{if(m=f?Kt(f):window,g=m.nodeName&&m.nodeName.toLowerCase(),g==="select"||g==="input"&&m.type==="file")var C=$p;else if(bu(m))if(xs)C=Wp;else{C=Hp;var E=Vp}else(g=m.nodeName)&&g.toLowerCase()==="input"&&(m.type==="checkbox"||m.type==="radio")&&(C=Bp);if(C&&(C=C(e,f))){Ss(h,C,n,p);break e}E&&E(e,m,f),e==="focusout"&&(E=m._wrapperState)&&E.controlled&&m.type==="number"&&Mo(m,"number",m.value)}switch(E=f?Kt(f):window,e){case"focusin":if(bu(E)||E.contentEditable==="true")Wt=E,Go=f,Un=null;break;case"focusout":Un=Go=Wt=null;break;case"mousedown":Zo=!0;break;case"contextmenu":case"mouseup":case"dragend":Zo=!1,ra(h,n,p);break;case"selectionchange":if(Xp)break;case"keydown":case"keyup":ra(h,n,p)}var N;if(Ui)e:{switch(e){case"compositionstart":var _="onCompositionStart";break e;case"compositionend":_="onCompositionEnd";break e;case"compositionupdate":_="onCompositionUpdate";break e}_=void 0}else Bt?ks(e,n)&&(_="onCompositionEnd"):e==="keydown"&&n.keyCode===229&&(_="onCompositionStart");if(_&&(gs&&n.locale!=="ko"&&(Bt||_!=="onCompositionStart"?_==="onCompositionEnd"&&Bt&&(N=ys()):(rt=p,Oi=("value"in rt)?rt.value:rt.textContent,Bt=!0)),E=cl(f,_),0<E.length&&(_=new Zu(_,e,null,n,p),h.push({event:_,listeners:E}),N?_.data=N:(N=ws(n),N!==null&&(_.data=N)))),N=Op?Fp(e,n):Mp(e,n))f=cl(f,"onBeforeInput"),0<f.length&&(p=new Zu("onBeforeInput","beforeinput",null,n,p),h.push({event:p,listeners:f}),p.data=N)}Is(h,t)})}function qn(e,t,n){return{instance:e,listener:t,currentTarget:n}}function cl(e,t){for(var n=t+"Capture",r=[];e!==null;){var l=e,o=l.stateNode;l.tag===5&&o!==null&&(l=o,o=Qn(e,n),o!=null&&r.unshift(qn(e,o,l)),o=Qn(e,t),o!=null&&r.push(qn(e,o,l))),e=e.return}return r}function At(e){if(e===null)return null;do e=e.return;while(e&&e.tag!==5);return e?e:null}function ia(e,t,n,r,l){for(var o=t._reactName,i=[];n!==null&&n!==r;){var u=n,a=u.alternate,f=u.stateNode;if(a!==null&&a===r)break;u.tag===5&&f!==null&&(u=f,l?(a=Qn(n,o),a!=null&&i.unshift(qn(n,a,u))):l||(a=Qn(n,o),a!=null&&i.push(qn(n,a,u)))),n=n.return}i.length!==0&&e.push({event:t,listeners:i})}function ua(e){return(typeof e==="string"?e:""+e).replace(Gp,`
`).replace(Zp,"")}function Vr(e,t,n){if(t=ua(t),ua(e)!==t&&n)throw Error(y(425))}function fl(){}function ei(e,t){return e==="textarea"||e==="noscript"||typeof t.children==="string"||typeof t.children==="number"||typeof t.dangerouslySetInnerHTML==="object"&&t.dangerouslySetInnerHTML!==null&&t.dangerouslySetInnerHTML.__html!=null}function jp(e){setTimeout(function(){throw e})}function ko(e,t){var n=t,r=0;do{var l=n.nextSibling;if(e.removeChild(n),l&&l.nodeType===8)if(n=l.data,n==="/$"){if(r===0){e.removeChild(l),Yn(t);return}r--}else n!=="$"&&n!=="$?"&&n!=="$!"||r++;n=l}while(n);Yn(t)}function at(e){for(;e!=null;e=e.nextSibling){var t=e.nodeType;if(t===1||t===3)break;if(t===8){if(t=e.data,t==="$"||t==="$!"||t==="$?")break;if(t==="/$")return null}}return e}function sa(e){e=e.previousSibling;for(var t=0;e;){if(e.nodeType===8){var n=e.data;if(n==="$"||n==="$!"||n==="$?"){if(t===0)return e;t--}else n==="/$"&&t++}e=e.previousSibling}return null}function Et(e){var t=e[Me];if(t)return t;for(var n=e.parentNode;n;){if(t=n[Ye]||n[Me]){if(n=t.alternate,t.child!==null||n!==null&&n.child!==null)for(e=sa(e);e!==null;){if(n=e[Me])return n;e=sa(e)}return t}e=n,n=e.parentNode}return null}function ur(e){return e=e[Me]||e[Ye],!e||e.tag!==5&&e.tag!==6&&e.tag!==13&&e.tag!==3?null:e}function Kt(e){if(e.tag===5||e.tag===6)return e.stateNode;throw Error(y(33))}function Ll(e){return e[jn]||null}function vt(e){return{current:e}}function D(e){0>Xt||(e.current=ri[Xt],ri[Xt]=null,Xt--)}function L(e,t){Xt++,ri[Xt]=e.current,e.current=t}function on(e,t){var n=e.type.contextTypes;if(!n)return mt;var r=e.stateNode;if(r&&r.__reactInternalMemoizedUnmaskedChildContext===t)return r.__reactInternalMemoizedMaskedChildContext;var l={},o;for(o in n)l[o]=t[o];return r&&(e=e.stateNode,e.__reactInternalMemoizedUnmaskedChildContext=t,e.__reactInternalMemoizedMaskedChildContext=l),l}function de(e){return e=e.childContextTypes,e!==null&&e!==void 0}function dl(){D(fe),D(re)}function ca(e,t,n){if(re.current!==mt)throw Error(y(168));L(re,t),L(fe,n)}function Os(e,t,n){var r=e.stateNode;if(t=t.childContextTypes,typeof r.getChildContext!=="function")return n;r=r.getChildContext();for(var l in r)if(!(l in t))throw Error(y(108,Vd(e)||"Unknown",l));return V({},n,r)}function pl(e){return e=(e=e.stateNode)&&e.__reactInternalMemoizedMergedChildContext||mt,zt=re.current,L(re,e),L(fe,fe.current),!0}function fa(e,t,n){var r=e.stateNode;if(!r)throw Error(y(169));n?(e=Os(e,t,zt),r.__reactInternalMemoizedMergedChildContext=e,D(fe),D(re),L(re,e)):D(fe),L(fe,n)}function Fs(e){Be===null?Be=[e]:Be.push(e)}function tm(e){Il=!0,Fs(e)}function yt(){if(!wo&&Be!==null){wo=!0;var e=0,t=R;try{var n=Be;for(R=1;e<n.length;e++){var r=n[e];do r=r(!0);while(r!==null)}Be=null,Il=!1}catch(l){throw Be!==null&&(Be=Be.slice(e+1)),is(Ri,yt),l}finally{R=t,wo=!1}}return null}function xt(e,t){Yt[Gt++]=hl,Yt[Gt++]=ml,ml=e,hl=t}function Ms(e,t,n){ke[we++]=We,ke[we++]=Qe,ke[we++]=Rt,Rt=e;var r=We;e=Qe;var l=32-Re(r)-1;r&=~(1<<l),n+=1;var o=32-Re(t)+l;if(30<o){var i=l-l%5;o=(r&(1<<i)-1).toString(32),r>>=i,l-=i,We=1<<32-Re(t)+l|n<<l|r,Qe=o+e}else We=1<<o|n<<l|r,Qe=e}function $i(e){e.return!==null&&(xt(e,1),Ms(e,1,0))}function Vi(e){for(;e===ml;)ml=Yt[--Gt],Yt[Gt]=null,hl=Yt[--Gt],Yt[Gt]=null;for(;e===Rt;)Rt=ke[--we],ke[we]=null,Qe=ke[--we],ke[we]=null,We=ke[--we],ke[we]=null}function Us(e,t){var n=Se(5,null,null,0);n.elementType="DELETED",n.stateNode=t,n.return=e,t=e.deletions,t===null?(e.deletions=[n],e.flags|=16):t.push(n)}function da(e,t){switch(e.tag){case 5:var n=e.type;return t=t.nodeType!==1||n.toLowerCase()!==t.nodeName.toLowerCase()?null:t,t!==null?(e.stateNode=t,ve=e,he=at(t.firstChild),!0):!1;case 6:return t=e.pendingProps===""||t.nodeType!==3?null:t,t!==null?(e.stateNode=t,ve=e,he=null,!0):!1;case 13:return t=t.nodeType!==8?null:t,t!==null?(n=Rt!==null?{id:We,overflow:Qe}:null,e.memoizedState={dehydrated:t,treeContext:n,retryLane:1073741824},n=Se(18,null,null,0),n.stateNode=t,n.return=e,e.child=n,ve=e,he=null,!0):!1;default:return!1}}function li(e){return(e.mode&1)!==0&&(e.flags&128)===0}function oi(e){if(F){var t=he;if(t){var n=t;if(!da(e,t)){if(li(e))throw Error(y(418));t=at(n.nextSibling);var r=ve;t&&da(e,t)?Us(r,n):(e.flags=e.flags&-4097|2,F=!1,ve=e)}}else{if(li(e))throw Error(y(418));e.flags=e.flags&-4097|2,F=!1,ve=e}}}function pa(e){for(e=e.return;e!==null&&e.tag!==5&&e.tag!==3&&e.tag!==13;)e=e.return;ve=e}function Hr(e){if(e!==ve)return!1;if(!F)return pa(e),F=!0,!1;var t;if((t=e.tag!==3)&&!(t=e.tag!==5)&&(t=e.type,t=t!=="head"&&t!=="body"&&!ei(e.type,e.memoizedProps)),t&&(t=he)){if(li(e))throw As(),Error(y(418));for(;t;)Us(e,t),t=at(t.nextSibling)}if(pa(e),e.tag===13){if(e=e.memoizedState,e=e!==null?e.dehydrated:null,!e)throw Error(y(317));e:{e=e.nextSibling;for(t=0;e;){if(e.nodeType===8){var n=e.data;if(n==="/$"){if(t===0){he=at(e.nextSibling);break e}t--}else n!=="$"&&n!=="$!"&&n!=="$?"||t++}e=e.nextSibling}he=null}}else he=ve?at(e.stateNode.nextSibling):null;return!0}function As(){for(var e=he;e;)e=at(e.nextSibling)}function un(){he=ve=null,F=!1}function Hi(e){ze===null?ze=[e]:ze.push(e)}function xn(e,t,n){if(e=n.ref,e!==null&&typeof e!=="function"&&typeof e!=="object"){if(n._owner){if(n=n._owner,n){if(n.tag!==1)throw Error(y(309));var r=n.stateNode}if(!r)throw Error(y(147,e));var l=r,o=""+e;if(t!==null&&t.ref!==null&&typeof t.ref==="function"&&t.ref._stringRef===o)return t.ref;return t=function(i){var u=l.refs;i===null?delete u[o]:u[o]=i},t._stringRef=o,t}if(typeof e!=="string")throw Error(y(284));if(!n._owner)throw Error(y(290,e))}return e}function Br(e,t){throw e=Object.prototype.toString.call(t),Error(y(31,e==="[object Object]"?"object with keys {"+Object.keys(t).join(", ")+"}":e))}function ma(e){var t=e._init;return t(e._payload)}function $s(e){function t(c,s){if(e){var d=c.deletions;d===null?(c.deletions=[s],c.flags|=16):d.push(s)}}function n(c,s){if(!e)return null;for(;s!==null;)t(c,s),s=s.sibling;return null}function r(c,s){for(c=new Map;s!==null;)s.key!==null?c.set(s.key,s):c.set(s.index,s),s=s.sibling;return c}function l(c,s){return c=dt(c,s),c.index=0,c.sibling=null,c}function o(c,s,d){if(c.index=d,!e)return c.flags|=1048576,s;if(d=c.alternate,d!==null)return d=d.index,d<s?(c.flags|=2,s):d;return c.flags|=2,s}function i(c){return e&&c.alternate===null&&(c.flags|=2),c}function u(c,s,d,v){if(s===null||s.tag!==6)return s=Po(d,c.mode,v),s.return=c,s;return s=l(s,d),s.return=c,s}function a(c,s,d,v){var C=d.type;if(C===Ht)return p(c,s,d.props.children,v,d.key);if(s!==null&&(s.elementType===C||typeof C==="object"&&C!==null&&C.$$typeof===be&&ma(C)===s.type))return v=l(s,d.props),v.ref=xn(c,s,d),v.return=c,v;return v=nl(d.type,d.key,d.props,null,c.mode,v),v.ref=xn(c,s,d),v.return=c,v}function f(c,s,d,v){if(s===null||s.tag!==4||s.stateNode.containerInfo!==d.containerInfo||s.stateNode.implementation!==d.implementation)return s=To(d,c.mode,v),s.return=c,s;return s=l(s,d.children||[]),s.return=c,s}function p(c,s,d,v,C){if(s===null||s.tag!==7)return s=Tt(d,c.mode,v,C),s.return=c,s;return s=l(s,d),s.return=c,s}function h(c,s,d){if(typeof s==="string"&&s!==""||typeof s==="number")return s=Po(""+s,c.mode,d),s.return=c,s;if(typeof s==="object"&&s!==null){switch(s.$$typeof){case Lr:return d=nl(s.type,s.key,s.props,null,c.mode,d),d.ref=xn(c,null,s),d.return=c,d;case Vt:return s=To(s,c.mode,d),s.return=c,s;case be:var v=s._init;return h(c,v(s._payload),d)}if(_n(s)||gn(s))return s=Tt(s,c.mode,d,null),s.return=c,s;Br(c,s)}return null}function m(c,s,d,v){var C=s!==null?s.key:null;if(typeof d==="string"&&d!==""||typeof d==="number")return C!==null?null:u(c,s,""+d,v);if(typeof d==="object"&&d!==null){switch(d.$$typeof){case Lr:return d.key===C?a(c,s,d,v):null;case Vt:return d.key===C?f(c,s,d,v):null;case be:return C=d._init,m(c,s,C(d._payload),v)}if(_n(d)||gn(d))return C!==null?null:p(c,s,d,v,null);Br(c,d)}return null}function g(c,s,d,v,C){if(typeof v==="string"&&v!==""||typeof v==="number")return c=c.get(d)||null,u(s,c,""+v,C);if(typeof v==="object"&&v!==null){switch(v.$$typeof){case Lr:return c=c.get(v.key===null?d:v.key)||null,a(s,c,v,C);case Vt:return c=c.get(v.key===null?d:v.key)||null,f(s,c,v,C);case be:var E=v._init;return g(c,s,d,E(v._payload),C)}if(_n(v)||gn(v))return c=c.get(d)||null,p(s,c,v,C,null);Br(s,v)}return null}function k(c,s,d,v){for(var C=null,E=null,N=s,_=s=0,W=null;N!==null&&_<d.length;_++){N.index>_?(W=N,N=null):W=N.sibling;var T=m(c,N,d[_],v);if(T===null){N===null&&(N=W);break}e&&N&&T.alternate===null&&t(c,N),s=o(T,s,_),E===null?C=T:E.sibling=T,E=T,N=W}if(_===d.length)return n(c,N),F&&xt(c,_),C;if(N===null){for(;_<d.length;_++)N=h(c,d[_],v),N!==null&&(s=o(N,s,_),E===null?C=N:E.sibling=N,E=N);return F&&xt(c,_),C}for(N=r(c,N);_<d.length;_++)W=g(N,c,_,d[_],v),W!==null&&(e&&W.alternate!==null&&N.delete(W.key===null?_:W.key),s=o(W,s,_),E===null?C=W:E.sibling=W,E=W);return e&&N.forEach(function($e){return t(c,$e)}),F&&xt(c,_),C}function S(c,s,d,v){var C=gn(d);if(typeof C!=="function")throw Error(y(150));if(d=C.call(d),d==null)throw Error(y(151));for(var E=C=null,N=s,_=s=0,W=null,T=d.next();N!==null&&!T.done;_++,T=d.next()){N.index>_?(W=N,N=null):W=N.sibling;var $e=m(c,N,T.value,v);if($e===null){N===null&&(N=W);break}e&&N&&$e.alternate===null&&t(c,N),s=o($e,s,_),E===null?C=$e:E.sibling=$e,E=$e,N=W}if(T.done)return n(c,N),F&&xt(c,_),C;if(N===null){for(;!T.done;_++,T=d.next())T=h(c,T.value,v),T!==null&&(s=o(T,s,_),E===null?C=T:E.sibling=T,E=T);return F&&xt(c,_),C}for(N=r(c,N);!T.done;_++,T=d.next())T=g(N,c,_,T.value,v),T!==null&&(e&&T.alternate!==null&&N.delete(T.key===null?_:T.key),s=o(T,s,_),E===null?C=T:E.sibling=T,E=T);return e&&N.forEach(function(U){return t(c,U)}),F&&xt(c,_),C}function O(c,s,d,v){if(typeof d==="object"&&d!==null&&d.type===Ht&&d.key===null&&(d=d.props.children),typeof d==="object"&&d!==null){switch(d.$$typeof){case Lr:e:{for(var C=d.key,E=s;E!==null;){if(E.key===C){if(C=d.type,C===Ht){if(E.tag===7){n(c,E.sibling),s=l(E,d.props.children),s.return=c,c=s;break e}}else if(E.elementType===C||typeof C==="object"&&C!==null&&C.$$typeof===be&&ma(C)===E.type){n(c,E.sibling),s=l(E,d.props),s.ref=xn(c,E,d),s.return=c,c=s;break e}n(c,E);break}else t(c,E);E=E.sibling}d.type===Ht?(s=Tt(d.props.children,c.mode,v,d.key),s.return=c,c=s):(v=nl(d.type,d.key,d.props,null,c.mode,v),v.ref=xn(c,s,d),v.return=c,c=v)}return i(c);case Vt:e:{for(E=d.key;s!==null;){if(s.key===E)if(s.tag===4&&s.stateNode.containerInfo===d.containerInfo&&s.stateNode.implementation===d.implementation){n(c,s.sibling),s=l(s,d.children||[]),s.return=c,c=s;break e}else{n(c,s);break}else t(c,s);s=s.sibling}s=To(d,c.mode,v),s.return=c,c=s}return i(c);case be:return E=d._init,O(c,s,E(d._payload),v)}if(_n(d))return k(c,s,d,v);if(gn(d))return S(c,s,d,v);Br(c,d)}return typeof d==="string"&&d!==""||typeof d==="number"?(d=""+d,s!==null&&s.tag===6?(n(c,s.sibling),s=l(s,d),s.return=c,c=s):(n(c,s),s=Po(d,c.mode,v),s.return=c,c=s),i(c)):n(c,s)}return O}function Wi(){Bi=Zt=yl=null}function Qi(e){var t=vl.current;D(vl),e._currentValue=t}function ii(e,t,n){for(;e!==null;){var r=e.alternate;if((e.childLanes&t)!==t?(e.childLanes|=t,r!==null&&(r.childLanes|=t)):r!==null&&(r.childLanes&t)!==t&&(r.childLanes|=t),e===n)break;e=e.return}}function nn(e,t){yl=e,Bi=Zt=null,e=e.dependencies,e!==null&&e.firstContext!==null&&((e.lanes&t)!==0&&(ce=!0),e.firstContext=null)}function Ce(e){var t=e._currentValue;if(Bi!==e)if(e={context:e,memoizedValue:t,next:null},Zt===null){if(yl===null)throw Error(y(308));Zt=e,yl.dependencies={lanes:0,firstContext:e}}else Zt=Zt.next=e;return t}function Ki(e){Nt===null?Nt=[e]:Nt.push(e)}function Hs(e,t,n,r){var l=t.interleaved;return l===null?(n.next=n,Ki(t)):(n.next=l.next,l.next=n),t.interleaved=n,Ge(e,r)}function Ge(e,t){e.lanes|=t;var n=e.alternate;n!==null&&(n.lanes|=t),n=e;for(e=e.return;e!==null;)e.childLanes|=t,n=e.alternate,n!==null&&(n.childLanes|=t),n=e,e=e.return;return n.tag===3?n.stateNode:null}function Xi(e){e.updateQueue={baseState:e.memoizedState,firstBaseUpdate:null,lastBaseUpdate:null,shared:{pending:null,interleaved:null,lanes:0},effects:null}}function Bs(e,t){e=e.updateQueue,t.updateQueue===e&&(t.updateQueue={baseState:e.baseState,firstBaseUpdate:e.firstBaseUpdate,lastBaseUpdate:e.lastBaseUpdate,shared:e.shared,effects:e.effects})}function Ke(e,t){return{eventTime:e,lane:t,tag:0,payload:null,callback:null,next:null}}function st(e,t,n){var r=e.updateQueue;if(r===null)return null;if(r=r.shared,(z&2)!==0){var l=r.pending;return l===null?t.next=t:(t.next=l.next,l.next=t),r.pending=t,Ge(e,n)}return l=r.interleaved,l===null?(t.next=t,Ki(r)):(t.next=l.next,l.next=t),r.interleaved=t,Ge(e,n)}function Jr(e,t,n){if(t=t.updateQueue,t!==null&&(t=t.shared,(n&4194240)!==0)){var r=t.lanes;r&=e.pendingLanes,n|=r,t.lanes=n,Li(e,n)}}function ha(e,t){var{updateQueue:n,alternate:r}=e;if(r!==null&&(r=r.updateQueue,n===r)){var l=null,o=null;if(n=n.firstBaseUpdate,n!==null){do{var i={eventTime:n.eventTime,lane:n.lane,tag:n.tag,payload:n.payload,callback:n.callback,next:null};o===null?l=o=i:o=o.next=i,n=n.next}while(n!==null);o===null?l=o=t:o=o.next=t}else l=o=t;n={baseState:r.baseState,firstBaseUpdate:l,lastBaseUpdate:o,shared:r.shared,effects:r.effects},e.updateQueue=n;return}e=n.lastBaseUpdate,e===null?n.firstBaseUpdate=t:e.next=t,n.lastBaseUpdate=t}function gl(e,t,n,r){var l=e.updateQueue;et=!1;var{firstBaseUpdate:o,lastBaseUpdate:i}=l,u=l.shared.pending;if(u!==null){l.shared.pending=null;var a=u,f=a.next;a.next=null,i===null?o=f:i.next=f,i=a;var p=e.alternate;p!==null&&(p=p.updateQueue,u=p.lastBaseUpdate,u!==i&&(u===null?p.firstBaseUpdate=f:u.next=f,p.lastBaseUpdate=a))}if(o!==null){var h=l.baseState;i=0,p=f=a=null,u=o;do{var{lane:m,eventTime:g}=u;if((r&m)===m){p!==null&&(p=p.next={eventTime:g,lane:0,tag:u.tag,payload:u.payload,callback:u.callback,next:null});e:{var k=e,S=u;switch(m=t,g=n,S.tag){case 1:if(k=S.payload,typeof k==="function"){h=k.call(g,h,m);break e}h=k;break e;case 3:k.flags=k.flags&-65537|128;case 0:if(k=S.payload,m=typeof k==="function"?k.call(g,h,m):k,m===null||m===void 0)break e;h=V({},h,m);break e;case 2:et=!0}}u.callback!==null&&u.lane!==0&&(e.flags|=64,m=l.effects,m===null?l.effects=[u]:m.push(u))}else g={eventTime:g,lane:m,tag:u.tag,payload:u.payload,callback:u.callback,next:null},p===null?(f=p=g,a=h):p=p.next=g,i|=m;if(u=u.next,u===null)if(u=l.shared.pending,u===null)break;else m=u,u=m.next,m.next=null,l.lastBaseUpdate=m,l.shared.pending=null}while(1);if(p===null&&(a=h),l.baseState=a,l.firstBaseUpdate=f,l.lastBaseUpdate=p,t=l.shared.interleaved,t!==null){l=t;do i|=l.lane,l=l.next;while(l!==t)}else o===null&&(l.shared.lanes=0);It|=i,e.lanes=i,e.memoizedState=h}}function va(e,t,n){if(e=t.effects,t.effects=null,e!==null)for(t=0;t<e.length;t++){var r=e[t],l=r.callback;if(l!==null){if(r.callback=null,r=n,typeof l!=="function")throw Error(y(191,l));l.call(r)}}}function _t(e){if(e===ar)throw Error(y(174));return e}function Yi(e,t){switch(L(er,t),L(bn,e),L(Ae,ar),e=t.nodeType,e){case 9:case 11:t=(t=t.documentElement)?t.namespaceURI:Ao(null,"");break;default:e=e===8?t.parentNode:t,t=e.namespaceURI||null,e=e.tagName,t=Ao(t,e)}D(Ae),L(Ae,t)}function sn(){D(Ae),D(bn),D(er)}function Ws(e){_t(er.current);var t=_t(Ae.current),n=Ao(t,e.type);t!==n&&(L(bn,e),L(Ae,n))}function Gi(e){bn.current===e&&(D(Ae),D(bn))}function kl(e){for(var t=e;t!==null;){if(t.tag===13){var n=t.memoizedState;if(n!==null&&(n=n.dehydrated,n===null||n.data==="$?"||n.data==="$!"))return t}else if(t.tag===19&&t.memoizedProps.revealOrder!==void 0){if((t.flags&128)!==0)return t}else if(t.child!==null){t.child.return=t,t=t.child;continue}if(t===e)break;for(;t.sibling===null;){if(t.return===null||t.return===e)return null;t=t.return}t.sibling.return=t.return,t=t.sibling}return null}function Zi(){for(var e=0;e<So.length;e++)So[e]._workInProgressVersionPrimary=null;So.length=0}function ee(){throw Error(y(321))}function Ji(e,t){if(t===null)return!1;for(var n=0;n<t.length&&n<e.length;n++)if(!Ie(e[n],t[n]))return!1;return!0}function qi(e,t,n,r,l,o){if(Lt=o,$=t,t.memoizedState=null,t.updateQueue=null,t.lanes=0,qr.current=e===null||e.memoizedState===null?um:am,e=n(r,l),An){o=0;do{if(An=!1,tr=0,25<=o)throw Error(y(301));o+=1,G=X=null,t.updateQueue=null,qr.current=sm,e=n(r,l)}while(An)}if(qr.current=Sl,t=X!==null&&X.next!==null,Lt=0,G=X=$=null,wl=!1,t)throw Error(y(300));return e}function ji(){var e=tr!==0;return tr=0,e}function Fe(){var e={memoizedState:null,baseState:null,baseQueue:null,queue:null,next:null};return G===null?$.memoizedState=G=e:G=G.next=e,G}function Ee(){if(X===null){var e=$.alternate;e=e!==null?e.memoizedState:null}else e=X.next;var t=G===null?$.memoizedState:G.next;if(t!==null)G=t,X=e;else{if(e===null)throw Error(y(310));X=e,e={memoizedState:X.memoizedState,baseState:X.baseState,baseQueue:X.baseQueue,queue:X.queue,next:null},G===null?$.memoizedState=G=e:G=G.next=e}return G}function nr(e,t){return typeof t==="function"?t(e):t}function Co(e){var t=Ee(),n=t.queue;if(n===null)throw Error(y(311));n.lastRenderedReducer=e;var r=X,l=r.baseQueue,o=n.pending;if(o!==null){if(l!==null){var i=l.next;l.next=o.next,o.next=i}r.baseQueue=l=o,n.pending=null}if(l!==null){o=l.next,r=r.baseState;var u=i=null,a=null,f=o;do{var p=f.lane;if((Lt&p)===p)a!==null&&(a=a.next={lane:0,action:f.action,hasEagerState:f.hasEagerState,eagerState:f.eagerState,next:null}),r=f.hasEagerState?f.eagerState:e(r,f.action);else{var h={lane:p,action:f.action,hasEagerState:f.hasEagerState,eagerState:f.eagerState,next:null};a===null?(u=a=h,i=r):a=a.next=h,$.lanes|=p,It|=p}f=f.next}while(f!==null&&f!==o);a===null?i=r:a.next=u,Ie(r,t.memoizedState)||(ce=!0),t.memoizedState=r,t.baseState=i,t.baseQueue=a,n.lastRenderedState=r}if(e=n.interleaved,e!==null){l=e;do o=l.lane,$.lanes|=o,It|=o,l=l.next;while(l!==e)}else l===null&&(n.lanes=0);return[t.memoizedState,n.dispatch]}function Eo(e){var t=Ee(),n=t.queue;if(n===null)throw Error(y(311));n.lastRenderedReducer=e;var{dispatch:r,pending:l}=n,o=t.memoizedState;if(l!==null){n.pending=null;var i=l=l.next;do o=e(o,i.action),i=i.next;while(i!==l);Ie(o,t.memoizedState)||(ce=!0),t.memoizedState=o,t.baseQueue===null&&(t.baseState=o),n.lastRenderedState=o}return[o,r]}function Qs(){}function Ks(e,t){var n=$,r=Ee(),l=t(),o=!Ie(r.memoizedState,l);if(o&&(r.memoizedState=l,ce=!0),r=r.queue,bi(Gs.bind(null,n,r,e),[e]),r.getSnapshot!==t||o||G!==null&&G.memoizedState.tag&1){if(n.flags|=2048,rr(9,Ys.bind(null,n,r,l,t),void 0,null),Z===null)throw Error(y(349));(Lt&30)!==0||Xs(n,t,l)}return l}function Xs(e,t,n){e.flags|=16384,e={getSnapshot:t,value:n},t=$.updateQueue,t===null?(t={lastEffect:null,stores:null},$.updateQueue=t,t.stores=[e]):(n=t.stores,n===null?t.stores=[e]:n.push(e))}function Ys(e,t,n,r){t.value=n,t.getSnapshot=r,Zs(t)&&Js(e)}function Gs(e,t,n){return n(function(){Zs(t)&&Js(e)})}function Zs(e){var t=e.getSnapshot;e=e.value;try{var n=t();return!Ie(e,n)}catch(r){return!0}}function Js(e){var t=Ge(e,1);t!==null&&Le(t,e,1,-1)}function ya(e){var t=Fe();return typeof e==="function"&&(e=e()),t.memoizedState=t.baseState=e,e={pending:null,interleaved:null,lanes:0,dispatch:null,lastRenderedReducer:nr,lastRenderedState:e},t.queue=e,e=e.dispatch=im.bind(null,$,e),[t.memoizedState,e]}function rr(e,t,n,r){return e={tag:e,create:t,destroy:n,deps:r,next:null},t=$.updateQueue,t===null?(t={lastEffect:null,stores:null},$.updateQueue=t,t.lastEffect=e.next=e):(n=t.lastEffect,n===null?t.lastEffect=e.next=e:(r=n.next,n.next=e,e.next=r,t.lastEffect=e)),e}function qs(){return Ee().memoizedState}function jr(e,t,n,r){var l=Fe();$.flags|=e,l.memoizedState=rr(1|t,n,void 0,r===void 0?null:r)}function Dl(e,t,n,r){var l=Ee();r=r===void 0?null:r;var o=void 0;if(X!==null){var i=X.memoizedState;if(o=i.destroy,r!==null&&Ji(r,i.deps)){l.memoizedState=rr(t,n,o,r);return}}$.flags|=e,l.memoizedState=rr(1|t,n,o,r)}function ga(e,t){return jr(8390656,8,e,t)}function bi(e,t){return Dl(2048,8,e,t)}function js(e,t){return Dl(4,2,e,t)}function bs(e,t){return Dl(4,4,e,t)}function ec(e,t){if(typeof t==="function")return e=e(),t(e),function(){t(null)};if(t!==null&&t!==void 0)return e=e(),t.current=e,function(){t.current=null}}function tc(e,t,n){return n=n!==null&&n!==void 0?n.concat([e]):null,Dl(4,4,ec.bind(null,t,e),n)}function eu(){}function nc(e,t){var n=Ee();t=t===void 0?null:t;var r=n.memoizedState;if(r!==null&&t!==null&&Ji(t,r[1]))return r[0];return n.memoizedState=[e,t],e}function rc(e,t){var n=Ee();t=t===void 0?null:t;var r=n.memoizedState;if(r!==null&&t!==null&&Ji(t,r[1]))return r[0];return e=e(),n.memoizedState=[e,t],e}function lc(e,t,n){if((Lt&21)===0)return e.baseState&&(e.baseState=!1,ce=!0),e.memoizedState=n;return Ie(n,t)||(n=ss(),$.lanes|=n,It|=n,e.baseState=!0),t}function lm(e,t){var n=R;R=n!==0&&4>n?n:4,e(!0);var r=xo.transition;xo.transition={};try{e(!1),t()}finally{R=n,xo.transition=r}}function oc(){return Ee().memoizedState}function om(e,t,n){var r=ft(e);if(n={lane:r,action:n,hasEagerState:!1,eagerState:null,next:null},ic(e))uc(t,n);else if(n=Hs(e,t,n,r),n!==null){var l=ie();Le(n,e,r,l),ac(n,t,r)}}function im(e,t,n){var r=ft(e),l={lane:r,action:n,hasEagerState:!1,eagerState:null,next:null};if(ic(e))uc(t,l);else{var o=e.alternate;if(e.lanes===0&&(o===null||o.lanes===0)&&(o=t.lastRenderedReducer,o!==null))try{var i=t.lastRenderedState,u=o(i,n);if(l.hasEagerState=!0,l.eagerState=u,Ie(u,i)){var a=t.interleaved;a===null?(l.next=l,Ki(t)):(l.next=a.next,a.next=l),t.interleaved=l;return}}catch(f){}finally{}n=Hs(e,t,l,r),n!==null&&(l=ie(),Le(n,e,r,l),ac(n,t,r))}}function ic(e){var t=e.alternate;return e===$||t!==null&&t===$}function uc(e,t){An=wl=!0;var n=e.pending;n===null?t.next=t:(t.next=n.next,n.next=t),e.pending=t}function ac(e,t,n){if((n&4194240)!==0){var r=t.lanes;r&=e.pendingLanes,n|=r,t.lanes=n,Li(e,n)}}function Pe(e,t){if(e&&e.defaultProps){t=V({},t),e=e.defaultProps;for(var n in e)t[n]===void 0&&(t[n]=e[n]);return t}return t}function ui(e,t,n,r){t=e.memoizedState,n=n(r,t),n=n===null||n===void 0?t:V({},t,n),e.memoizedState=n,e.lanes===0&&(e.updateQueue.baseState=n)}function ka(e,t,n,r,l,o,i){return e=e.stateNode,typeof e.shouldComponentUpdate==="function"?e.shouldComponentUpdate(r,o,i):t.prototype&&t.prototype.isPureReactComponent?!Zn(n,r)||!Zn(l,o):!0}function sc(e,t,n){var r=!1,l=mt,o=t.contextType;return typeof o==="object"&&o!==null?o=Ce(o):(l=de(t)?zt:re.current,r=t.contextTypes,o=(r=r!==null&&r!==void 0)?on(e,l):mt),t=new t(n,o),e.memoizedState=t.state!==null&&t.state!==void 0?t.state:null,t.updater=Ol,e.stateNode=t,t._reactInternals=e,r&&(e=e.stateNode,e.__reactInternalMemoizedUnmaskedChildContext=l,e.__reactInternalMemoizedMaskedChildContext=o),t}function wa(e,t,n,r){e=t.state,typeof t.componentWillReceiveProps==="function"&&t.componentWillReceiveProps(n,r),typeof t.UNSAFE_componentWillReceiveProps==="function"&&t.UNSAFE_componentWillReceiveProps(n,r),t.state!==e&&Ol.enqueueReplaceState(t,t.state,null)}function ai(e,t,n,r){var l=e.stateNode;l.props=n,l.state=e.memoizedState,l.refs={},Xi(e);var o=t.contextType;typeof o==="object"&&o!==null?l.context=Ce(o):(o=de(t)?zt:re.current,l.context=on(e,o)),l.state=e.memoizedState,o=t.getDerivedStateFromProps,typeof o==="function"&&(ui(e,t,o,n),l.state=e.memoizedState),typeof t.getDerivedStateFromProps==="function"||typeof l.getSnapshotBeforeUpdate==="function"||typeof l.UNSAFE_componentWillMount!=="function"&&typeof l.componentWillMount!=="function"||(t=l.state,typeof l.componentWillMount==="function"&&l.componentWillMount(),typeof l.UNSAFE_componentWillMount==="function"&&l.UNSAFE_componentWillMount(),t!==l.state&&Ol.enqueueReplaceState(l,l.state,null),gl(e,n,l,r),l.state=e.memoizedState),typeof l.componentDidMount==="function"&&(e.flags|=4194308)}function cn(e,t){try{var n="",r=t;do n+=$d(r),r=r.return;while(r);var l=n}catch(o){l=`
Error generating stack: `+o.message+`
`+o.stack}return{value:e,source:t,stack:l,digest:null}}function No(e,t,n){return{value:e,source:null,stack:n!=null?n:null,digest:t!=null?t:null}}function si(e,t){try{console.error(t.value)}catch(n){setTimeout(function(){throw n})}}function cc(e,t,n){n=Ke(-1,n),n.tag=3,n.payload={element:null};var r=t.value;return n.callback=function(){Cl||(Cl=!0,ki=r),si(e,t)},n}function fc(e,t,n){n=Ke(-1,n),n.tag=3;var r=e.type.getDerivedStateFromError;if(typeof r==="function"){var l=t.value;n.payload=function(){return r(l)},n.callback=function(){si(e,t)}}var o=e.stateNode;return o!==null&&typeof o.componentDidCatch==="function"&&(n.callback=function(){si(e,t),typeof r!=="function"&&(ct===null?ct=new Set([this]):ct.add(this));var i=t.stack;this.componentDidCatch(t.value,{componentStack:i!==null?i:""})}),n}function Sa(e,t,n){var r=e.pingCache;if(r===null){r=e.pingCache=new cm;var l=new Set;r.set(t,l)}else l=r.get(t),l===void 0&&(l=new Set,r.set(t,l));l.has(n)||(l.add(n),e=Em.bind(null,e,t,n),t.then(e,e))}function xa(e){do{var t;if(t=e.tag===13)t=e.memoizedState,t=t!==null?t.dehydrated!==null?!0:!1:!0;if(t)return e;e=e.return}while(e!==null);return null}function Ca(e,t,n,r,l){if((e.mode&1)===0)return e===t?e.flags|=65536:(e.flags|=128,n.flags|=131072,n.flags&=-52805,n.tag===1&&(n.alternate===null?n.tag=17:(t=Ke(-1,1),t.tag=2,st(n,t,1))),n.lanes|=1),e;return e.flags|=65536,e.lanes=l,e}function oe(e,t,n,r){t.child=e===null?Vs(t,null,n,r):an(t,e.child,n,r)}function Ea(e,t,n,r,l){n=n.render;var o=t.ref;if(nn(t,l),r=qi(e,t,n,r,o,l),n=ji(),e!==null&&!ce)return t.updateQueue=e.updateQueue,t.flags&=-2053,e.lanes&=~l,Ze(e,t,l);return F&&n&&$i(t),t.flags|=1,oe(e,t,r,l),t.child}function Na(e,t,n,r,l){if(e===null){var o=n.type;if(typeof o==="function"&&!au(o)&&o.defaultProps===void 0&&n.compare===null&&n.defaultProps===void 0)return t.tag=15,t.type=o,dc(e,t,o,r,l);return e=nl(n.type,null,r,t,t.mode,l),e.ref=t.ref,e.return=t,t.child=e}if(o=e.child,(e.lanes&l)===0){var i=o.memoizedProps;if(n=n.compare,n=n!==null?n:Zn,n(i,r)&&e.ref===t.ref)return Ze(e,t,l)}return t.flags|=1,e=dt(o,r),e.ref=t.ref,e.return=t,t.child=e}function dc(e,t,n,r,l){if(e!==null){var o=e.memoizedProps;if(Zn(o,r)&&e.ref===t.ref)if(ce=!1,t.pendingProps=r=o,(e.lanes&l)!==0)(e.flags&131072)!==0&&(ce=!0);else return t.lanes=e.lanes,Ze(e,t,l)}return ci(e,t,n,r,l)}function pc(e,t,n){var r=t.pendingProps,l=r.children,o=e!==null?e.memoizedState:null;if(r.mode==="hidden")if((t.mode&1)===0)t.memoizedState={baseLanes:0,cachePool:null,transitions:null},L(qt,me),me|=n;else{if((n&1073741824)===0)return e=o!==null?o.baseLanes|n:n,t.lanes=t.childLanes=1073741824,t.memoizedState={baseLanes:e,cachePool:null,transitions:null},t.updateQueue=null,L(qt,me),me|=e,null;t.memoizedState={baseLanes:0,cachePool:null,transitions:null},r=o!==null?o.baseLanes:n,L(qt,me),me|=r}else o!==null?(r=o.baseLanes|n,t.memoizedState=null):r=n,L(qt,me),me|=r;return oe(e,t,l,n),t.child}function mc(e,t){var n=t.ref;if(e===null&&n!==null||e!==null&&e.ref!==n)t.flags|=512,t.flags|=2097152}function ci(e,t,n,r,l){var o=de(n)?zt:re.current;if(o=on(t,o),nn(t,l),n=qi(e,t,n,r,o,l),r=ji(),e!==null&&!ce)return t.updateQueue=e.updateQueue,t.flags&=-2053,e.lanes&=~l,Ze(e,t,l);return F&&r&&$i(t),t.flags|=1,oe(e,t,n,l),t.child}function _a(e,t,n,r,l){if(de(n)){var o=!0;pl(t)}else o=!1;if(nn(t,l),t.stateNode===null)br(e,t),sc(t,n,r),ai(t,n,r,l),r=!0;else if(e===null){var{stateNode:i,memoizedProps:u}=t;i.props=u;var a=i.context,f=n.contextType;typeof f==="object"&&f!==null?f=Ce(f):(f=de(n)?zt:re.current,f=on(t,f));var p=n.getDerivedStateFromProps,h=typeof p==="function"||typeof i.getSnapshotBeforeUpdate==="function";h||typeof i.UNSAFE_componentWillReceiveProps!=="function"&&typeof i.componentWillReceiveProps!=="function"||(u!==r||a!==f)&&wa(t,i,r,f),et=!1;var m=t.memoizedState;i.state=m,gl(t,r,i,l),a=t.memoizedState,u!==r||m!==a||fe.current||et?(typeof p==="function"&&(ui(t,n,p,r),a=t.memoizedState),(u=et||ka(t,n,u,r,m,a,f))?(h||typeof i.UNSAFE_componentWillMount!=="function"&&typeof i.componentWillMount!=="function"||(typeof i.componentWillMount==="function"&&i.componentWillMount(),typeof i.UNSAFE_componentWillMount==="function"&&i.UNSAFE_componentWillMount()),typeof i.componentDidMount==="function"&&(t.flags|=4194308)):(typeof i.componentDidMount==="function"&&(t.flags|=4194308),t.memoizedProps=r,t.memoizedState=a),i.props=r,i.state=a,i.context=f,r=u):(typeof i.componentDidMount==="function"&&(t.flags|=4194308),r=!1)}else{i=t.stateNode,Bs(e,t),u=t.memoizedProps,f=t.type===t.elementType?u:Pe(t.type,u),i.props=f,h=t.pendingProps,m=i.context,a=n.contextType,typeof a==="object"&&a!==null?a=Ce(a):(a=de(n)?zt:re.current,a=on(t,a));var g=n.getDerivedStateFromProps;(p=typeof g==="function"||typeof i.getSnapshotBeforeUpdate==="function")||typeof i.UNSAFE_componentWillReceiveProps!=="function"&&typeof i.componentWillReceiveProps!=="function"||(u!==h||m!==a)&&wa(t,i,r,a),et=!1,m=t.memoizedState,i.state=m,gl(t,r,i,l);var k=t.memoizedState;u!==h||m!==k||fe.current||et?(typeof g==="function"&&(ui(t,n,g,r),k=t.memoizedState),(f=et||ka(t,n,f,r,m,k,a)||!1)?(p||typeof i.UNSAFE_componentWillUpdate!=="function"&&typeof i.componentWillUpdate!=="function"||(typeof i.componentWillUpdate==="function"&&i.componentWillUpdate(r,k,a),typeof i.UNSAFE_componentWillUpdate==="function"&&i.UNSAFE_componentWillUpdate(r,k,a)),typeof i.componentDidUpdate==="function"&&(t.flags|=4),typeof i.getSnapshotBeforeUpdate==="function"&&(t.flags|=1024)):(typeof i.componentDidUpdate!=="function"||u===e.memoizedProps&&m===e.memoizedState||(t.flags|=4),typeof i.getSnapshotBeforeUpdate!=="function"||u===e.memoizedProps&&m===e.memoizedState||(t.flags|=1024),t.memoizedProps=r,t.memoizedState=k),i.props=r,i.state=k,i.context=a,r=f):(typeof i.componentDidUpdate!=="function"||u===e.memoizedProps&&m===e.memoizedState||(t.flags|=4),typeof i.getSnapshotBeforeUpdate!=="function"||u===e.memoizedProps&&m===e.memoizedState||(t.flags|=1024),r=!1)}return fi(e,t,n,r,o,l)}function fi(e,t,n,r,l,o){mc(e,t);var i=(t.flags&128)!==0;if(!r&&!i)return l&&fa(t,n,!1),Ze(e,t,o);r=t.stateNode,fm.current=t;var u=i&&typeof n.getDerivedStateFromError!=="function"?null:r.render();return t.flags|=1,e!==null&&i?(t.child=an(t,e.child,null,o),t.child=an(t,null,u,o)):oe(e,t,u,o),t.memoizedState=r.state,l&&fa(t,n,!0),t.child}function hc(e){var t=e.stateNode;t.pendingContext?ca(e,t.pendingContext,t.pendingContext!==t.context):t.context&&ca(e,t.context,!1),Yi(e,t.containerInfo)}function Pa(e,t,n,r,l){return un(),Hi(l),t.flags|=256,oe(e,t,n,r),t.child}function pi(e){return{baseLanes:e,cachePool:null,transitions:null}}function vc(e,t,n){var r=t.pendingProps,l=A.current,o=!1,i=(t.flags&128)!==0,u;if((u=i)||(u=e!==null&&e.memoizedState===null?!1:(l&2)!==0),u)o=!0,t.flags&=-129;else if(e===null||e.memoizedState!==null)l|=1;if(L(A,l&1),e===null){if(oi(t),e=t.memoizedState,e!==null&&(e=e.dehydrated,e!==null))return(t.mode&1)===0?t.lanes=1:e.data==="$!"?t.lanes=8:t.lanes=1073741824,null;return i=r.children,e=r.fallback,o?(r=t.mode,o=t.child,i={mode:"hidden",children:i},(r&1)===0&&o!==null?(o.childLanes=0,o.pendingProps=i):o=Ul(i,r,0,null),e=Tt(e,r,n,null),o.return=t,e.return=t,o.sibling=e,t.child=o,t.child.memoizedState=pi(n),t.memoizedState=di,e):tu(t,i)}if(l=e.memoizedState,l!==null&&(u=l.dehydrated,u!==null))return dm(e,t,i,r,u,l,n);if(o){o=r.fallback,i=t.mode,l=e.child,u=l.sibling;var a={mode:"hidden",children:r.children};return(i&1)===0&&t.child!==l?(r=t.child,r.childLanes=0,r.pendingProps=a,t.deletions=null):(r=dt(l,a),r.subtreeFlags=l.subtreeFlags&14680064),u!==null?o=dt(u,o):(o=Tt(o,i,n,null),o.flags|=2),o.return=t,r.return=t,r.sibling=o,t.child=r,r=o,o=t.child,i=e.child.memoizedState,i=i===null?pi(n):{baseLanes:i.baseLanes|n,cachePool:null,transitions:i.transitions},o.memoizedState=i,o.childLanes=e.childLanes&~n,t.memoizedState=di,r}return o=e.child,e=o.sibling,r=dt(o,{mode:"visible",children:r.children}),(t.mode&1)===0&&(r.lanes=n),r.return=t,r.sibling=null,e!==null&&(n=t.deletions,n===null?(t.deletions=[e],t.flags|=16):n.push(e)),t.child=r,t.memoizedState=null,r}function tu(e,t){return t=Ul({mode:"visible",children:t},e.mode,0,null),t.return=e,e.child=t}function Wr(e,t,n,r){return r!==null&&Hi(r),an(t,e.child,null,n),e=tu(t,t.pendingProps.children),e.flags|=2,t.memoizedState=null,e}function dm(e,t,n,r,l,o,i){if(n){if(t.flags&256)return t.flags&=-257,r=No(Error(y(422))),Wr(e,t,i,r);if(t.memoizedState!==null)return t.child=e.child,t.flags|=128,null;return o=r.fallback,l=t.mode,r=Ul({mode:"visible",children:r.children},l,0,null),o=Tt(o,l,i,null),o.flags|=2,r.return=t,o.return=t,r.sibling=o,t.child=r,(t.mode&1)!==0&&an(t,e.child,null,i),t.child.memoizedState=pi(i),t.memoizedState=di,o}if((t.mode&1)===0)return Wr(e,t,i,null);if(l.data==="$!"){if(r=l.nextSibling&&l.nextSibling.dataset,r)var u=r.dgst;return r=u,o=Error(y(419)),r=No(o,r,void 0),Wr(e,t,i,r)}if(u=(i&e.childLanes)!==0,ce||u){if(r=Z,r!==null){switch(i&-i){case 4:l=2;break;case 16:l=8;break;case 64:case 128:case 256:case 512:case 1024:case 2048:case 4096:case 8192:case 16384:case 32768:case 65536:case 131072:case 262144:case 524288:case 1048576:case 2097152:case 4194304:case 8388608:case 16777216:case 33554432:case 67108864:l=32;break;case 536870912:l=268435456;break;default:l=0}l=(l&(r.suspendedLanes|i))!==0?0:l,l!==0&&l!==o.retryLane&&(o.retryLane=l,Ge(e,l),Le(r,e,l,-1))}return uu(),r=No(Error(y(421))),Wr(e,t,i,r)}if(l.data==="$?")return t.flags|=128,t.child=e.child,t=Nm.bind(null,e),l._reactRetry=t,null;return e=o.treeContext,he=at(l.nextSibling),ve=t,F=!0,ze=null,e!==null&&(ke[we++]=We,ke[we++]=Qe,ke[we++]=Rt,We=e.id,Qe=e.overflow,Rt=t),t=tu(t,r.children),t.flags|=4096,t}function Ta(e,t,n){e.lanes|=t;var r=e.alternate;r!==null&&(r.lanes|=t),ii(e.return,t,n)}function _o(e,t,n,r,l){var o=e.memoizedState;o===null?e.memoizedState={isBackwards:t,rendering:null,renderingStartTime:0,last:r,tail:n,tailMode:l}:(o.isBackwards=t,o.rendering=null,o.renderingStartTime=0,o.last=r,o.tail=n,o.tailMode=l)}function yc(e,t,n){var r=t.pendingProps,l=r.revealOrder,o=r.tail;if(oe(e,t,r.children,n),r=A.current,(r&2)!==0)r=r&1|2,t.flags|=128;else{if(e!==null&&(e.flags&128)!==0)e:for(e=t.child;e!==null;){if(e.tag===13)e.memoizedState!==null&&Ta(e,n,t);else if(e.tag===19)Ta(e,n,t);else if(e.child!==null){e.child.return=e,e=e.child;continue}if(e===t)break e;for(;e.sibling===null;){if(e.return===null||e.return===t)break e;e=e.return}e.sibling.return=e.return,e=e.sibling}r&=1}if(L(A,r),(t.mode&1)===0)t.memoizedState=null;else switch(l){case"forwards":n=t.child;for(l=null;n!==null;)e=n.alternate,e!==null&&kl(e)===null&&(l=n),n=n.sibling;n=l,n===null?(l=t.child,t.child=null):(l=n.sibling,n.sibling=null),_o(t,!1,l,n,o);break;case"backwards":n=null,l=t.child;for(t.child=null;l!==null;){if(e=l.alternate,e!==null&&kl(e)===null){t.child=l;break}e=l.sibling,l.sibling=n,n=l,l=e}_o(t,!0,n,null,o);break;case"together":_o(t,!1,null,null,void 0);break;default:t.memoizedState=null}return t.child}function br(e,t){(t.mode&1)===0&&e!==null&&(e.alternate=null,t.alternate=null,t.flags|=2)}function Ze(e,t,n){if(e!==null&&(t.dependencies=e.dependencies),It|=t.lanes,(n&t.childLanes)===0)return null;if(e!==null&&t.child!==e.child)throw Error(y(153));if(t.child!==null){e=t.child,n=dt(e,e.pendingProps),t.child=n;for(n.return=t;e.sibling!==null;)e=e.sibling,n=n.sibling=dt(e,e.pendingProps),n.return=t;n.sibling=null}return t.child}function pm(e,t,n){switch(t.tag){case 3:hc(t),un();break;case 5:Ws(t);break;case 1:de(t.type)&&pl(t);break;case 4:Yi(t,t.stateNode.containerInfo);break;case 10:var r=t.type._context,l=t.memoizedProps.value;L(vl,r._currentValue),r._currentValue=l;break;case 13:if(r=t.memoizedState,r!==null){if(r.dehydrated!==null)return L(A,A.current&1),t.flags|=128,null;if((n&t.child.childLanes)!==0)return vc(e,t,n);return L(A,A.current&1),e=Ze(e,t,n),e!==null?e.sibling:null}L(A,A.current&1);break;case 19:if(r=(n&t.childLanes)!==0,(e.flags&128)!==0){if(r)return yc(e,t,n);t.flags|=128}if(l=t.memoizedState,l!==null&&(l.rendering=null,l.tail=null,l.lastEffect=null),L(A,A.current),r)break;else return null;case 22:case 23:return t.lanes=0,pc(e,t,n)}return Ze(e,t,n)}function Cn(e,t){if(!F)switch(e.tailMode){case"hidden":t=e.tail;for(var n=null;t!==null;)t.alternate!==null&&(n=t),t=t.sibling;n===null?e.tail=null:n.sibling=null;break;case"collapsed":n=e.tail;for(var r=null;n!==null;)n.alternate!==null&&(r=n),n=n.sibling;r===null?t||e.tail===null?e.tail=null:e.tail.sibling=null:r.sibling=null}}function te(e){var t=e.alternate!==null&&e.alternate.child===e.child,n=0,r=0;if(t)for(var l=e.child;l!==null;)n|=l.lanes|l.childLanes,r|=l.subtreeFlags&14680064,r|=l.flags&14680064,l.return=e,l=l.sibling;else for(l=e.child;l!==null;)n|=l.lanes|l.childLanes,r|=l.subtreeFlags,r|=l.flags,l.return=e,l=l.sibling;return e.subtreeFlags|=r,e.childLanes=n,t}function mm(e,t,n){var r=t.pendingProps;switch(Vi(t),t.tag){case 2:case 16:case 15:case 0:case 11:case 7:case 8:case 12:case 9:case 14:return te(t),null;case 1:return de(t.type)&&dl(),te(t),null;case 3:if(r=t.stateNode,sn(),D(fe),D(re),Zi(),r.pendingContext&&(r.context=r.pendingContext,r.pendingContext=null),e===null||e.child===null)Hr(t)?t.flags|=4:e===null||e.memoizedState.isDehydrated&&(t.flags&256)===0||(t.flags|=1024,ze!==null&&(xi(ze),ze=null));return mi(e,t),te(t),null;case 5:Gi(t);var l=_t(er.current);if(n=t.type,e!==null&&t.stateNode!=null)kc(e,t,n,r,l),e.ref!==t.ref&&(t.flags|=512,t.flags|=2097152);else{if(!r){if(t.stateNode===null)throw Error(y(166));return te(t),null}if(e=_t(Ae.current),Hr(t)){r=t.stateNode,n=t.type;var o=t.memoizedProps;switch(r[Me]=t,r[jn]=o,e=(t.mode&1)!==0,n){case"dialog":I("cancel",r),I("close",r);break;case"iframe":case"object":case"embed":I("load",r);break;case"video":case"audio":for(l=0;l<In.length;l++)I(In[l],r);break;case"source":I("error",r);break;case"img":case"image":case"link":I("error",r),I("load",r);break;case"details":I("toggle",r);break;case"input":Au(r,o),I("invalid",r);break;case"select":r._wrapperState={wasMultiple:!!o.multiple},I("invalid",r);break;case"textarea":Vu(r,o),I("invalid",r)}$o(n,o),l=null;for(var i in o)if(o.hasOwnProperty(i)){var u=o[i];i==="children"?typeof u==="string"?r.textContent!==u&&(o.suppressHydrationWarning!==!0&&Vr(r.textContent,u,e),l=["children",u]):typeof u==="number"&&r.textContent!==""+u&&(o.suppressHydrationWarning!==!0&&Vr(r.textContent,u,e),l=["children",""+u]):Bn.hasOwnProperty(i)&&u!=null&&i==="onScroll"&&I("scroll",r)}switch(n){case"input":Ir(r),$u(r,o,!0);break;case"textarea":Ir(r),Hu(r);break;case"select":case"option":break;default:typeof o.onClick==="function"&&(r.onclick=fl)}r=l,t.updateQueue=r,r!==null&&(t.flags|=4)}else{i=l.nodeType===9?l:l.ownerDocument,e==="http://www.w3.org/1999/xhtml"&&(e=Ga(n)),e==="http://www.w3.org/1999/xhtml"?n==="script"?(e=i.createElement("div"),e.innerHTML="<script><\/script>",e=e.removeChild(e.firstChild)):typeof r.is==="string"?e=i.createElement(n,{is:r.is}):(e=i.createElement(n),n==="select"&&(i=e,r.multiple?i.multiple=!0:r.size&&(i.size=r.size))):e=i.createElementNS(e,n),e[Me]=t,e[jn]=r,gc(e,t,!1,!1),t.stateNode=e;e:{switch(i=Vo(n,r),n){case"dialog":I("cancel",e),I("close",e),l=r;break;case"iframe":case"object":case"embed":I("load",e),l=r;break;case"video":case"audio":for(l=0;l<In.length;l++)I(In[l],e);l=r;break;case"source":I("error",e),l=r;break;case"img":case"image":case"link":I("error",e),I("load",e),l=r;break;case"details":I("toggle",e),l=r;break;case"input":Au(e,r),l=Oo(e,r),I("invalid",e);break;case"option":l=r;break;case"select":e._wrapperState={wasMultiple:!!r.multiple},l=V({},r,{value:void 0}),I("invalid",e);break;case"textarea":Vu(e,r),l=Uo(e,r),I("invalid",e);break;default:l=r}$o(n,l),u=l;for(o in u)if(u.hasOwnProperty(o)){var a=u[o];o==="style"?qa(e,a):o==="dangerouslySetInnerHTML"?(a=a?a.__html:void 0,a!=null&&Za(e,a)):o==="children"?typeof a==="string"?(n!=="textarea"||a!=="")&&Wn(e,a):typeof a==="number"&&Wn(e,""+a):o!=="suppressContentEditableWarning"&&o!=="suppressHydrationWarning"&&o!=="autoFocus"&&(Bn.hasOwnProperty(o)?a!=null&&o==="onScroll"&&I("scroll",e):a!=null&&Ni(e,o,a,i))}switch(n){case"input":Ir(e),$u(e,r,!1);break;case"textarea":Ir(e),Hu(e);break;case"option":r.value!=null&&e.setAttribute("value",""+pt(r.value));break;case"select":e.multiple=!!r.multiple,o=r.value,o!=null?jt(e,!!r.multiple,o,!1):r.defaultValue!=null&&jt(e,!!r.multiple,r.defaultValue,!0);break;default:typeof l.onClick==="function"&&(e.onclick=fl)}switch(n){case"button":case"input":case"select":case"textarea":r=!!r.autoFocus;break e;case"img":r=!0;break e;default:r=!1}}r&&(t.flags|=4)}t.ref!==null&&(t.flags|=512,t.flags|=2097152)}return te(t),null;case 6:if(e&&t.stateNode!=null)wc(e,t,e.memoizedProps,r);else{if(typeof r!=="string"&&t.stateNode===null)throw Error(y(166));if(n=_t(er.current),_t(Ae.current),Hr(t)){if(r=t.stateNode,n=t.memoizedProps,r[Me]=t,o=r.nodeValue!==n){if(e=ve,e!==null)switch(e.tag){case 3:Vr(r.nodeValue,n,(e.mode&1)!==0);break;case 5:e.memoizedProps.suppressHydrationWarning!==!0&&Vr(r.nodeValue,n,(e.mode&1)!==0)}}o&&(t.flags|=4)}else r=(n.nodeType===9?n:n.ownerDocument).createTextNode(r),r[Me]=t,t.stateNode=r}return te(t),null;case 13:if(D(A),r=t.memoizedState,e===null||e.memoizedState!==null&&e.memoizedState.dehydrated!==null){if(F&&he!==null&&(t.mode&1)!==0&&(t.flags&128)===0)As(),un(),t.flags|=98560,o=!1;else if(o=Hr(t),r!==null&&r.dehydrated!==null){if(e===null){if(!o)throw Error(y(318));if(o=t.memoizedState,o=o!==null?o.dehydrated:null,!o)throw Error(y(317));o[Me]=t}else un(),(t.flags&128)===0&&(t.memoizedState=null),t.flags|=4;te(t),o=!1}else ze!==null&&(xi(ze),ze=null),o=!0;if(!o)return t.flags&65536?t:null}if((t.flags&128)!==0)return t.lanes=n,t;return r=r!==null,r!==(e!==null&&e.memoizedState!==null)&&r&&(t.child.flags|=8192,(t.mode&1)!==0&&(e===null||(A.current&1)!==0?Y===0&&(Y=3):uu())),t.updateQueue!==null&&(t.flags|=4),te(t),null;case 4:return sn(),mi(e,t),e===null&&Jn(t.stateNode.containerInfo),te(t),null;case 10:return Qi(t.type._context),te(t),null;case 17:return de(t.type)&&dl(),te(t),null;case 19:if(D(A),o=t.memoizedState,o===null)return te(t),null;if(r=(t.flags&128)!==0,i=o.rendering,i===null)if(r)Cn(o,!1);else{if(Y!==0||e!==null&&(e.flags&128)!==0)for(e=t.child;e!==null;){if(i=kl(e),i!==null){t.flags|=128,Cn(o,!1),r=i.updateQueue,r!==null&&(t.updateQueue=r,t.flags|=4),t.subtreeFlags=0,r=n;for(n=t.child;n!==null;)o=n,e=r,o.flags&=14680066,i=o.alternate,i===null?(o.childLanes=0,o.lanes=e,o.child=null,o.subtreeFlags=0,o.memoizedProps=null,o.memoizedState=null,o.updateQueue=null,o.dependencies=null,o.stateNode=null):(o.childLanes=i.childLanes,o.lanes=i.lanes,o.child=i.child,o.subtreeFlags=0,o.deletions=null,o.memoizedProps=i.memoizedProps,o.memoizedState=i.memoizedState,o.updateQueue=i.updateQueue,o.type=i.type,e=i.dependencies,o.dependencies=e===null?null:{lanes:e.lanes,firstContext:e.firstContext}),n=n.sibling;return L(A,A.current&1|2),t.child}e=e.sibling}o.tail!==null&&Q()>fn&&(t.flags|=128,r=!0,Cn(o,!1),t.lanes=4194304)}else{if(!r)if(e=kl(i),e!==null){if(t.flags|=128,r=!0,n=e.updateQueue,n!==null&&(t.updateQueue=n,t.flags|=4),Cn(o,!0),o.tail===null&&o.tailMode==="hidden"&&!i.alternate&&!F)return te(t),null}else 2*Q()-o.renderingStartTime>fn&&n!==1073741824&&(t.flags|=128,r=!0,Cn(o,!1),t.lanes=4194304);o.isBackwards?(i.sibling=t.child,t.child=i):(n=o.last,n!==null?n.sibling=i:t.child=i,o.last=i)}if(o.tail!==null)return t=o.tail,o.rendering=t,o.tail=t.sibling,o.renderingStartTime=Q(),t.sibling=null,n=A.current,L(A,r?n&1|2:n&1),t;return te(t),null;case 22:case 23:return iu(),r=t.memoizedState!==null,e!==null&&e.memoizedState!==null!==r&&(t.flags|=8192),r&&(t.mode&1)!==0?(me&1073741824)!==0&&(te(t),t.subtreeFlags&6&&(t.flags|=8192)):te(t),null;case 24:return null;case 25:return null}throw Error(y(156,t.tag))}function hm(e,t){switch(Vi(t),t.tag){case 1:return de(t.type)&&dl(),e=t.flags,e&65536?(t.flags=e&-65537|128,t):null;case 3:return sn(),D(fe),D(re),Zi(),e=t.flags,(e&65536)!==0&&(e&128)===0?(t.flags=e&-65537|128,t):null;case 5:return Gi(t),null;case 13:if(D(A),e=t.memoizedState,e!==null&&e.dehydrated!==null){if(t.alternate===null)throw Error(y(340));un()}return e=t.flags,e&65536?(t.flags=e&-65537|128,t):null;case 19:return D(A),null;case 4:return sn(),null;case 10:return Qi(t.type._context),null;case 22:case 23:return iu(),null;case 24:return null;default:return null}}function Jt(e,t){var n=e.ref;if(n!==null)if(typeof n==="function")try{n(null)}catch(r){H(e,t,r)}else n.current=null}function hi(e,t,n){try{n()}catch(r){H(e,t,r)}}function ym(e,t){if(jo=al,e=Ns(),Ai(e)){if("selectionStart"in e)var n={start:e.selectionStart,end:e.selectionEnd};else e:{n=(n=e.ownerDocument)&&n.defaultView||window;var r=n.getSelection&&n.getSelection();if(r&&r.rangeCount!==0){n=r.anchorNode;var{anchorOffset:l,focusNode:o}=r;r=r.focusOffset;try{n.nodeType,o.nodeType}catch(v){n=null;break e}var i=0,u=-1,a=-1,f=0,p=0,h=e,m=null;t:for(;;){for(var g;;){if(h!==n||l!==0&&h.nodeType!==3||(u=i+l),h!==o||r!==0&&h.nodeType!==3||(a=i+r),h.nodeType===3&&(i+=h.nodeValue.length),(g=h.firstChild)===null)break;m=h,h=g}for(;;){if(h===e)break t;if(m===n&&++f===l&&(u=i),m===o&&++p===r&&(a=i),(g=h.nextSibling)!==null)break;h=m,m=h.parentNode}h=g}n=u===-1||a===-1?null:{start:u,end:a}}else n=null}n=n||{start:0,end:0}}else n=null;bo={focusedElem:e,selectionRange:n},al=!1;for(x=t;x!==null;)if(t=x,e=t.child,(t.subtreeFlags&1028)!==0&&e!==null)e.return=t,x=e;else for(;x!==null;){t=x;try{var k=t.alternate;if((t.flags&1024)!==0)switch(t.tag){case 0:case 11:case 15:break;case 1:if(k!==null){var{memoizedProps:S,memoizedState:O}=k,c=t.stateNode,s=c.getSnapshotBeforeUpdate(t.elementType===t.type?S:Pe(t.type,S),O);c.__reactInternalSnapshotBeforeUpdate=s}break;case 3:var d=t.stateNode.containerInfo;d.nodeType===1?d.textContent="":d.nodeType===9&&d.documentElement&&d.removeChild(d.documentElement);break;case 5:case 6:case 4:case 17:break;default:throw Error(y(163))}}catch(v){H(t,t.return,v)}if(e=t.sibling,e!==null){e.return=t.return,x=e;break}x=t.return}return k=za,za=!1,k}function $n(e,t,n){var r=t.updateQueue;if(r=r!==null?r.lastEffect:null,r!==null){var l=r=r.next;do{if((l.tag&e)===e){var o=l.destroy;l.destroy=void 0,o!==void 0&&hi(t,n,o)}l=l.next}while(l!==r)}}function Fl(e,t){if(t=t.updateQueue,t=t!==null?t.lastEffect:null,t!==null){var n=t=t.next;do{if((n.tag&e)===e){var r=n.create;n.destroy=r()}n=n.next}while(n!==t)}}function vi(e){var t=e.ref;if(t!==null){var n=e.stateNode;switch(e.tag){case 5:e=n;break;default:e=n}typeof t==="function"?t(e):t.current=e}}function Sc(e){var t=e.alternate;t!==null&&(e.alternate=null,Sc(t)),e.child=null,e.deletions=null,e.sibling=null,e.tag===5&&(t=e.stateNode,t!==null&&(delete t[Me],delete t[jn],delete t[ni],delete t[bp],delete t[em])),e.stateNode=null,e.return=null,e.dependencies=null,e.memoizedProps=null,e.memoizedState=null,e.pendingProps=null,e.stateNode=null,e.updateQueue=null}function xc(e){return e.tag===5||e.tag===3||e.tag===4}function Ra(e){e:for(;;){for(;e.sibling===null;){if(e.return===null||xc(e.return))return null;e=e.return}e.sibling.return=e.return;for(e=e.sibling;e.tag!==5&&e.tag!==6&&e.tag!==18;){if(e.flags&2)continue e;if(e.child===null||e.tag===4)continue e;else e.child.return=e,e=e.child}if(!(e.flags&2))return e.stateNode}}function yi(e,t,n){var r=e.tag;if(r===5||r===6)e=e.stateNode,t?n.nodeType===8?n.parentNode.insertBefore(e,t):n.insertBefore(e,t):(n.nodeType===8?(t=n.parentNode,t.insertBefore(e,n)):(t=n,t.appendChild(e)),n=n._reactRootContainer,n!==null&&n!==void 0||t.onclick!==null||(t.onclick=fl));else if(r!==4&&(e=e.child,e!==null))for(yi(e,t,n),e=e.sibling;e!==null;)yi(e,t,n),e=e.sibling}function gi(e,t,n){var r=e.tag;if(r===5||r===6)e=e.stateNode,t?n.insertBefore(e,t):n.appendChild(e);else if(r!==4&&(e=e.child,e!==null))for(gi(e,t,n),e=e.sibling;e!==null;)gi(e,t,n),e=e.sibling}function je(e,t,n){for(n=n.child;n!==null;)Cc(e,t,n),n=n.sibling}function Cc(e,t,n){if(Ue&&typeof Ue.onCommitFiberUnmount==="function")try{Ue.onCommitFiberUnmount(Pl,n)}catch(u){}switch(n.tag){case 5:ne||Jt(n,t);case 6:var r=J,l=Te;J=null,je(e,t,n),J=r,Te=l,J!==null&&(Te?(e=J,n=n.stateNode,e.nodeType===8?e.parentNode.removeChild(n):e.removeChild(n)):J.removeChild(n.stateNode));break;case 18:J!==null&&(Te?(e=J,n=n.stateNode,e.nodeType===8?ko(e.parentNode,n):e.nodeType===1&&ko(e,n),Yn(e)):ko(J,n.stateNode));break;case 4:r=J,l=Te,J=n.stateNode.containerInfo,Te=!0,je(e,t,n),J=r,Te=l;break;case 0:case 11:case 14:case 15:if(!ne&&(r=n.updateQueue,r!==null&&(r=r.lastEffect,r!==null))){l=r=r.next;do{var o=l,i=o.destroy;o=o.tag,i!==void 0&&((o&2)!==0?hi(n,t,i):(o&4)!==0&&hi(n,t,i)),l=l.next}while(l!==r)}je(e,t,n);break;case 1:if(!ne&&(Jt(n,t),r=n.stateNode,typeof r.componentWillUnmount==="function"))try{r.props=n.memoizedProps,r.state=n.memoizedState,r.componentWillUnmount()}catch(u){H(n,t,u)}je(e,t,n);break;case 21:je(e,t,n);break;case 22:n.mode&1?(ne=(r=ne)||n.memoizedState!==null,je(e,t,n),ne=r):je(e,t,n);break;default:je(e,t,n)}}function La(e){var t=e.updateQueue;if(t!==null){e.updateQueue=null;var n=e.stateNode;n===null&&(n=e.stateNode=new vm),t.forEach(function(r){var l=_m.bind(null,e,r);n.has(r)||(n.add(r),r.then(l,l))})}}function _e(e,t){var n=t.deletions;if(n!==null)for(var r=0;r<n.length;r++){var l=n[r];try{var o=e,i=t,u=i;e:for(;u!==null;){switch(u.tag){case 5:J=u.stateNode,Te=!1;break e;case 3:J=u.stateNode.containerInfo,Te=!0;break e;case 4:J=u.stateNode.containerInfo,Te=!0;break e}u=u.return}if(J===null)throw Error(y(160));Cc(o,i,l),J=null,Te=!1;var a=l.alternate;a!==null&&(a.return=null),l.return=null}catch(f){H(l,t,f)}}if(t.subtreeFlags&12854)for(t=t.child;t!==null;)Ec(t,e),t=t.sibling}function Ec(e,t){var{alternate:n,flags:r}=e;switch(e.tag){case 0:case 11:case 14:case 15:if(_e(t,e),Oe(e),r&4){try{$n(3,e,e.return),Fl(3,e)}catch(S){H(e,e.return,S)}try{$n(5,e,e.return)}catch(S){H(e,e.return,S)}}break;case 1:_e(t,e),Oe(e),r&512&&n!==null&&Jt(n,n.return);break;case 5:if(_e(t,e),Oe(e),r&512&&n!==null&&Jt(n,n.return),e.flags&32){var l=e.stateNode;try{Wn(l,"")}catch(S){H(e,e.return,S)}}if(r&4&&(l=e.stateNode,l!=null)){var o=e.memoizedProps,i=n!==null?n.memoizedProps:o,u=e.type,a=e.updateQueue;if(e.updateQueue=null,a!==null)try{u==="input"&&o.type==="radio"&&o.name!=null&&Xa(l,o),Vo(u,i);var f=Vo(u,o);for(i=0;i<a.length;i+=2){var p=a[i],h=a[i+1];p==="style"?qa(l,h):p==="dangerouslySetInnerHTML"?Za(l,h):p==="children"?Wn(l,h):Ni(l,p,h,f)}switch(u){case"input":Fo(l,o);break;case"textarea":Ya(l,o);break;case"select":var m=l._wrapperState.wasMultiple;l._wrapperState.wasMultiple=!!o.multiple;var g=o.value;g!=null?jt(l,!!o.multiple,g,!1):m!==!!o.multiple&&(o.defaultValue!=null?jt(l,!!o.multiple,o.defaultValue,!0):jt(l,!!o.multiple,o.multiple?[]:"",!1))}l[jn]=o}catch(S){H(e,e.return,S)}}break;case 6:if(_e(t,e),Oe(e),r&4){if(e.stateNode===null)throw Error(y(162));l=e.stateNode,o=e.memoizedProps;try{l.nodeValue=o}catch(S){H(e,e.return,S)}}break;case 3:if(_e(t,e),Oe(e),r&4&&n!==null&&n.memoizedState.isDehydrated)try{Yn(t.containerInfo)}catch(S){H(e,e.return,S)}break;case 4:_e(t,e),Oe(e);break;case 13:_e(t,e),Oe(e),l=e.child,l.flags&8192&&(o=l.memoizedState!==null,l.stateNode.isHidden=o,!o||l.alternate!==null&&l.alternate.memoizedState!==null||(lu=Q())),r&4&&La(e);break;case 22:if(p=n!==null&&n.memoizedState!==null,e.mode&1?(ne=(f=ne)||p,_e(t,e),ne=f):_e(t,e),Oe(e),r&8192){if(f=e.memoizedState!==null,(e.stateNode.isHidden=f)&&!p&&(e.mode&1)!==0)for(x=e,p=e.child;p!==null;){for(h=x=p;x!==null;){switch(m=x,g=m.child,m.tag){case 0:case 11:case 14:case 15:$n(4,m,m.return);break;case 1:Jt(m,m.return);var k=m.stateNode;if(typeof k.componentWillUnmount==="function"){r=m,n=m.return;try{t=r,k.props=t.memoizedProps,k.state=t.memoizedState,k.componentWillUnmount()}catch(S){H(r,n,S)}}break;case 5:Jt(m,m.return);break;case 22:if(m.memoizedState!==null){Da(h);continue}}g!==null?(g.return=m,x=g):Da(h)}p=p.sibling}e:for(p=null,h=e;;){if(h.tag===5){if(p===null){p=h;try{l=h.stateNode,f?(o=l.style,typeof o.setProperty==="function"?o.setProperty("display","none","important"):o.display="none"):(u=h.stateNode,a=h.memoizedProps.style,i=a!==void 0&&a!==null&&a.hasOwnProperty("display")?a.display:null,u.style.display=Ja("display",i))}catch(S){H(e,e.return,S)}}}else if(h.tag===6){if(p===null)try{h.stateNode.nodeValue=f?"":h.memoizedProps}catch(S){H(e,e.return,S)}}else if((h.tag!==22&&h.tag!==23||h.memoizedState===null||h===e)&&h.child!==null){h.child.return=h,h=h.child;continue}if(h===e)break e;for(;h.sibling===null;){if(h.return===null||h.return===e)break e;p===h&&(p=null),h=h.return}p===h&&(p=null),h.sibling.return=h.return,h=h.sibling}}break;case 19:_e(t,e),Oe(e),r&4&&La(e);break;case 21:break;default:_e(t,e),Oe(e)}}function Oe(e){var t=e.flags;if(t&2){try{e:{for(var n=e.return;n!==null;){if(xc(n)){var r=n;break e}n=n.return}throw Error(y(160))}switch(r.tag){case 5:var l=r.stateNode;r.flags&32&&(Wn(l,""),r.flags&=-33);var o=Ra(e);gi(e,o,l);break;case 3:case 4:var i=r.stateNode.containerInfo,u=Ra(e);yi(e,u,i);break;default:throw Error(y(161))}}catch(a){H(e,e.return,a)}e.flags&=-3}t&4096&&(e.flags&=-4097)}function gm(e,t,n){x=e,Nc(e,t,n)}function Nc(e,t,n){for(var r=(e.mode&1)!==0;x!==null;){var l=x,o=l.child;if(l.tag===22&&r){var i=l.memoizedState!==null||Qr;if(!i){var u=l.alternate,a=u!==null&&u.memoizedState!==null||ne;u=Qr;var f=ne;if(Qr=i,(ne=a)&&!f)for(x=l;x!==null;)i=x,a=i.child,i.tag===22&&i.memoizedState!==null?Oa(l):a!==null?(a.return=i,x=a):Oa(l);for(;o!==null;)x=o,Nc(o,t,n),o=o.sibling;x=l,Qr=u,ne=f}Ia(e,t,n)}else(l.subtreeFlags&8772)!==0&&o!==null?(o.return=l,x=o):Ia(e,t,n)}}function Ia(e){for(;x!==null;){var t=x;if((t.flags&8772)!==0){var n=t.alternate;try{if((t.flags&8772)!==0)switch(t.tag){case 0:case 11:case 15:ne||Fl(5,t);break;case 1:var r=t.stateNode;if(t.flags&4&&!ne)if(n===null)r.componentDidMount();else{var l=t.elementType===t.type?n.memoizedProps:Pe(t.type,n.memoizedProps);r.componentDidUpdate(l,n.memoizedState,r.__reactInternalSnapshotBeforeUpdate)}var o=t.updateQueue;o!==null&&va(t,o,r);break;case 3:var i=t.updateQueue;if(i!==null){if(n=null,t.child!==null)switch(t.child.tag){case 5:n=t.child.stateNode;break;case 1:n=t.child.stateNode}va(t,i,n)}break;case 5:var u=t.stateNode;if(n===null&&t.flags&4){n=u;var a=t.memoizedProps;switch(t.type){case"button":case"input":case"select":case"textarea":a.autoFocus&&n.focus();break;case"img":a.src&&(n.src=a.src)}}break;case 6:break;case 4:break;case 12:break;case 13:if(t.memoizedState===null){var f=t.alternate;if(f!==null){var p=f.memoizedState;if(p!==null){var h=p.dehydrated;h!==null&&Yn(h)}}}break;case 19:case 17:case 21:case 22:case 23:case 25:break;default:throw Error(y(163))}ne||t.flags&512&&vi(t)}catch(m){H(t,t.return,m)}}if(t===e){x=null;break}if(n=t.sibling,n!==null){n.return=t.return,x=n;break}x=t.return}}function Da(e){for(;x!==null;){var t=x;if(t===e){x=null;break}var n=t.sibling;if(n!==null){n.return=t.return,x=n;break}x=t.return}}function Oa(e){for(;x!==null;){var t=x;try{switch(t.tag){case 0:case 11:case 15:var n=t.return;try{Fl(4,t)}catch(a){H(t,n,a)}break;case 1:var r=t.stateNode;if(typeof r.componentDidMount==="function"){var l=t.return;try{r.componentDidMount()}catch(a){H(t,l,a)}}var o=t.return;try{vi(t)}catch(a){H(t,o,a)}break;case 5:var i=t.return;try{vi(t)}catch(a){H(t,i,a)}}}catch(a){H(t,t.return,a)}if(t===e){x=null;break}var u=t.sibling;if(u!==null){u.return=t.return,x=u;break}x=t.return}}function ie(){return(z&6)!==0?Q():el!==-1?el:el=Q()}function ft(e){if((e.mode&1)===0)return 1;if((z&2)!==0&&q!==0)return q&-q;if(nm.transition!==null)return tl===0&&(tl=ss()),tl;if(e=R,e!==0)return e;return e=window.event,e=e===void 0?16:vs(e.type),e}function Le(e,t,n,r){if(50<Hn)throw Hn=0,wi=null,Error(y(185));if(or(e,n,r),(z&2)===0||e!==Z)e===Z&&((z&2)===0&&(Ml|=n),Y===4&&nt(e,q)),pe(e,r),n===1&&z===0&&(t.mode&1)===0&&(fn=Q()+500,Il&&yt())}function pe(e,t){var n=e.callbackNode;lp(e,t);var r=ul(e,e===Z?q:0);if(r===0)n!==null&&Qu(n),e.callbackNode=null,e.callbackPriority=0;else if(t=r&-r,e.callbackPriority!==t){if(n!=null&&Qu(n),t===1)e.tag===0?tm(Fa.bind(null,e)):Fs(Fa.bind(null,e)),qp(function(){(z&6)===0&&yt()}),n=null;else{switch(cs(r)){case 1:n=Ri;break;case 4:n=us;break;case 16:n=il;break;case 536870912:n=as;break;default:n=il}n=Dc(n,_c.bind(null,e))}e.callbackPriority=t,e.callbackNode=n}}function _c(e,t){if(el=-1,tl=0,(z&6)!==0)throw Error(y(327));var n=e.callbackNode;if(rn()&&e.callbackNode!==n)return null;var r=ul(e,e===Z?q:0);if(r===0)return null;if((r&30)!==0||(r&e.expiredLanes)!==0||t)t=Nl(e,r);else{t=r;var l=z;z|=2;var o=Tc();if(Z!==e||q!==t)He=null,fn=Q()+500,Pt(e,t);do try{xm();break}catch(u){Pc(e,u)}while(1);Wi(),xl.current=o,z=l,K!==null?t=0:(Z=null,q=0,t=Y)}if(t!==0){if(t===2&&(l=Ko(e),l!==0&&(r=l,t=Si(e,l))),t===1)throw n=lr,Pt(e,0),nt(e,r),pe(e,Q()),n;if(t===6)nt(e,r);else{if(l=e.current.alternate,(r&30)===0&&!wm(l)&&(t=Nl(e,r),t===2&&(o=Ko(e),o!==0&&(r=o,t=Si(e,o))),t===1))throw n=lr,Pt(e,0),nt(e,r),pe(e,Q()),n;switch(e.finishedWork=l,e.finishedLanes=r,t){case 0:case 1:throw Error(y(345));case 2:Ct(e,se,He);break;case 3:if(nt(e,r),(r&130023424)===r&&(t=lu+500-Q(),10<t)){if(ul(e,0)!==0)break;if(l=e.suspendedLanes,(l&r)!==r){ie(),e.pingedLanes|=e.suspendedLanes&l;break}e.timeoutHandle=ti(Ct.bind(null,e,se,He),t);break}Ct(e,se,He);break;case 4:if(nt(e,r),(r&4194240)===r)break;t=e.eventTimes;for(l=-1;0<r;){var i=31-Re(r);o=1<<i,i=t[i],i>l&&(l=i),r&=~o}if(r=l,r=Q()-r,r=(120>r?120:480>r?480:1080>r?1080:1920>r?1920:3000>r?3000:4320>r?4320:1960*km(r/1960))-r,10<r){e.timeoutHandle=ti(Ct.bind(null,e,se,He),r);break}Ct(e,se,He);break;case 5:Ct(e,se,He);break;default:throw Error(y(329))}}}return pe(e,Q()),e.callbackNode===n?_c.bind(null,e):null}function Si(e,t){var n=Vn;return e.current.memoizedState.isDehydrated&&(Pt(e,t).flags|=256),e=Nl(e,t),e!==2&&(t=se,se=n,t!==null&&xi(t)),e}function xi(e){se===null?se=e:se.push.apply(se,e)}function wm(e){for(var t=e;;){if(t.flags&16384){var n=t.updateQueue;if(n!==null&&(n=n.stores,n!==null))for(var r=0;r<n.length;r++){var l=n[r],o=l.getSnapshot;l=l.value;try{if(!Ie(o(),l))return!1}catch(i){return!1}}}if(n=t.child,t.subtreeFlags&16384&&n!==null)n.return=t,t=n;else{if(t===e)break;for(;t.sibling===null;){if(t.return===null||t.return===e)return!0;t=t.return}t.sibling.return=t.return,t=t.sibling}}return!0}function nt(e,t){t&=~ru,t&=~Ml,e.suspendedLanes|=t,e.pingedLanes&=~t;for(e=e.expirationTimes;0<t;){var n=31-Re(t),r=1<<n;e[n]=-1,t&=~r}}function Fa(e){if((z&6)!==0)throw Error(y(327));rn();var t=ul(e,0);if((t&1)===0)return pe(e,Q()),null;var n=Nl(e,t);if(e.tag!==0&&n===2){var r=Ko(e);r!==0&&(t=r,n=Si(e,r))}if(n===1)throw n=lr,Pt(e,0),nt(e,t),pe(e,Q()),n;if(n===6)throw Error(y(345));return e.finishedWork=e.current.alternate,e.finishedLanes=t,Ct(e,se,He),pe(e,Q()),null}function ou(e,t){var n=z;z|=1;try{return e(t)}finally{z=n,z===0&&(fn=Q()+500,Il&&yt())}}function Dt(e){lt!==null&&lt.tag===0&&(z&6)===0&&rn();var t=z;z|=1;var n=xe.transition,r=R;try{if(xe.transition=null,R=1,e)return e()}finally{R=r,xe.transition=n,z=t,(z&6)===0&&yt()}}function iu(){me=qt.current,D(qt)}function Pt(e,t){e.finishedWork=null,e.finishedLanes=0;var n=e.timeoutHandle;if(n!==-1&&(e.timeoutHandle=-1,Jp(n)),K!==null)for(n=K.return;n!==null;){var r=n;switch(Vi(r),r.tag){case 1:r=r.type.childContextTypes,r!==null&&r!==void 0&&dl();break;case 3:sn(),D(fe),D(re),Zi();break;case 5:Gi(r);break;case 4:sn();break;case 13:D(A);break;case 19:D(A);break;case 10:Qi(r.type._context);break;case 22:case 23:iu()}n=n.return}if(Z=e,K=e=dt(e.current,null),q=me=t,Y=0,lr=null,ru=Ml=It=0,se=Vn=null,Nt!==null){for(t=0;t<Nt.length;t++)if(n=Nt[t],r=n.interleaved,r!==null){n.interleaved=null;var l=r.next,o=n.pending;if(o!==null){var i=o.next;o.next=l,r.next=i}n.pending=r}Nt=null}return e}function Pc(e,t){do{var n=K;try{if(Wi(),qr.current=Sl,wl){for(var r=$.memoizedState;r!==null;){var l=r.queue;l!==null&&(l.pending=null),r=r.next}wl=!1}if(Lt=0,G=X=$=null,An=!1,tr=0,nu.current=null,n===null||n.return===null){Y=1,lr=t,K=null;break}e:{var o=e,i=n.return,u=n,a=t;if(t=q,u.flags|=32768,a!==null&&typeof a==="object"&&typeof a.then==="function"){var f=a,p=u,h=p.tag;if((p.mode&1)===0&&(h===0||h===11||h===15)){var m=p.alternate;m?(p.updateQueue=m.updateQueue,p.memoizedState=m.memoizedState,p.lanes=m.lanes):(p.updateQueue=null,p.memoizedState=null)}var g=xa(i);if(g!==null){g.flags&=-257,Ca(g,i,u,o,t),g.mode&1&&Sa(o,f,t),t=g,a=f;var k=t.updateQueue;if(k===null){var S=new Set;S.add(a),t.updateQueue=S}else k.add(a);break e}else{if((t&1)===0){Sa(o,f,t),uu();break e}a=Error(y(426))}}else if(F&&u.mode&1){var O=xa(i);if(O!==null){(O.flags&65536)===0&&(O.flags|=256),Ca(O,i,u,o,t),Hi(cn(a,u));break e}}o=a=cn(a,u),Y!==4&&(Y=2),Vn===null?Vn=[o]:Vn.push(o),o=i;do{switch(o.tag){case 3:o.flags|=65536,t&=-t,o.lanes|=t;var c=cc(o,a,t);ha(o,c);break e;case 1:u=a;var{type:s,stateNode:d}=o;if((o.flags&128)===0&&(typeof s.getDerivedStateFromError==="function"||d!==null&&typeof d.componentDidCatch==="function"&&(ct===null||!ct.has(d)))){o.flags|=65536,t&=-t,o.lanes|=t;var v=fc(o,u,t);ha(o,v);break e}}o=o.return}while(o!==null)}Rc(n)}catch(C){t=C,K===n&&n!==null&&(K=n=n.return);continue}break}while(1)}function Tc(){var e=xl.current;return xl.current=Sl,e===null?Sl:e}function uu(){if(Y===0||Y===3||Y===2)Y=4;Z===null||(It&268435455)===0&&(Ml&268435455)===0||nt(Z,q)}function Nl(e,t){var n=z;z|=2;var r=Tc();if(Z!==e||q!==t)He=null,Pt(e,t);do try{Sm();break}catch(l){Pc(e,l)}while(1);if(Wi(),z=n,xl.current=r,K!==null)throw Error(y(261));return Z=null,q=0,Y}function Sm(){for(;K!==null;)zc(K)}function xm(){for(;K!==null&&!Zd();)zc(K)}function zc(e){var t=Ic(e.alternate,e,me);e.memoizedProps=e.pendingProps,t===null?Rc(e):K=t,nu.current=null}function Rc(e){var t=e;do{var n=t.alternate;if(e=t.return,(t.flags&32768)===0){if(n=mm(n,t,me),n!==null){K=n;return}}else{if(n=hm(n,t),n!==null){n.flags&=32767,K=n;return}if(e!==null)e.flags|=32768,e.subtreeFlags=0,e.deletions=null;else{Y=6,K=null;return}}if(t=t.sibling,t!==null){K=t;return}K=t=e}while(t!==null);Y===0&&(Y=5)}function Ct(e,t,n){var r=R,l=xe.transition;try{xe.transition=null,R=1,Cm(e,t,n,r)}finally{xe.transition=l,R=r}return null}function Cm(e,t,n,r){do rn();while(lt!==null);if((z&6)!==0)throw Error(y(327));n=e.finishedWork;var l=e.finishedLanes;if(n===null)return null;if(e.finishedWork=null,e.finishedLanes=0,n===e.current)throw Error(y(177));e.callbackNode=null,e.callbackPriority=0;var o=n.lanes|n.childLanes;if(op(e,o),e===Z&&(K=Z=null,q=0),(n.subtreeFlags&2064)===0&&(n.flags&2064)===0||Kr||(Kr=!0,Dc(il,function(){return rn(),null})),o=(n.flags&15990)!==0,(n.subtreeFlags&15990)!==0||o){o=xe.transition,xe.transition=null;var i=R;R=1;var u=z;z|=4,nu.current=null,ym(e,n),Ec(n,e),Kp(bo),al=!!jo,bo=jo=null,e.current=n,gm(n,e,l),Jd(),z=u,R=i,xe.transition=o}else e.current=n;if(Kr&&(Kr=!1,lt=e,El=l),o=e.pendingLanes,o===0&&(ct=null),bd(n.stateNode,r),pe(e,Q()),t!==null)for(r=e.onRecoverableError,n=0;n<t.length;n++)l=t[n],r(l.value,{componentStack:l.stack,digest:l.digest});if(Cl)throw Cl=!1,e=ki,ki=null,e;return(El&1)!==0&&e.tag!==0&&rn(),o=e.pendingLanes,(o&1)!==0?e===wi?Hn++:(Hn=0,wi=e):Hn=0,yt(),null}function rn(){if(lt!==null){var e=cs(El),t=xe.transition,n=R;try{if(xe.transition=null,R=16>e?16:e,lt===null)var r=!1;else{if(e=lt,lt=null,El=0,(z&6)!==0)throw Error(y(331));var l=z;z|=4;for(x=e.current;x!==null;){var o=x,i=o.child;if((x.flags&16)!==0){var u=o.deletions;if(u!==null){for(var a=0;a<u.length;a++){var f=u[a];for(x=f;x!==null;){var p=x;switch(p.tag){case 0:case 11:case 15:$n(8,p,o)}var h=p.child;if(h!==null)h.return=p,x=h;else for(;x!==null;){p=x;var{sibling:m,return:g}=p;if(Sc(p),p===f){x=null;break}if(m!==null){m.return=g,x=m;break}x=g}}}var k=o.alternate;if(k!==null){var S=k.child;if(S!==null){k.child=null;do{var O=S.sibling;S.sibling=null,S=O}while(S!==null)}}x=o}}if((o.subtreeFlags&2064)!==0&&i!==null)i.return=o,x=i;else e:for(;x!==null;){if(o=x,(o.flags&2048)!==0)switch(o.tag){case 0:case 11:case 15:$n(9,o,o.return)}var c=o.sibling;if(c!==null){c.return=o.return,x=c;break e}x=o.return}}var s=e.current;for(x=s;x!==null;){i=x;var d=i.child;if((i.subtreeFlags&2064)!==0&&d!==null)d.return=i,x=d;else e:for(i=s;x!==null;){if(u=x,(u.flags&2048)!==0)try{switch(u.tag){case 0:case 11:case 15:Fl(9,u)}}catch(C){H(u,u.return,C)}if(u===i){x=null;break e}var v=u.sibling;if(v!==null){v.return=u.return,x=v;break e}x=u.return}}if(z=l,yt(),Ue&&typeof Ue.onPostCommitFiberRoot==="function")try{Ue.onPostCommitFiberRoot(Pl,e)}catch(C){}r=!0}return r}finally{R=n,xe.transition=t}}return!1}function Ma(e,t,n){t=cn(n,t),t=cc(e,t,1),e=st(e,t,1),t=ie(),e!==null&&(or(e,1,t),pe(e,t))}function H(e,t,n){if(e.tag===3)Ma(e,e,n);else for(;t!==null;){if(t.tag===3){Ma(t,e,n);break}else if(t.tag===1){var r=t.stateNode;if(typeof t.type.getDerivedStateFromError==="function"||typeof r.componentDidCatch==="function"&&(ct===null||!ct.has(r))){e=cn(n,e),e=fc(t,e,1),t=st(t,e,1),e=ie(),t!==null&&(or(t,1,e),pe(t,e));break}}t=t.return}}function Em(e,t,n){var r=e.pingCache;r!==null&&r.delete(t),t=ie(),e.pingedLanes|=e.suspendedLanes&n,Z===e&&(q&n)===n&&(Y===4||Y===3&&(q&130023424)===q&&500>Q()-lu?Pt(e,0):ru|=n),pe(e,t)}function Lc(e,t){t===0&&((e.mode&1)===0?t=1:(t=Fr,Fr<<=1,(Fr&130023424)===0&&(Fr=4194304)));var n=ie();e=Ge(e,t),e!==null&&(or(e,t,n),pe(e,n))}function Nm(e){var t=e.memoizedState,n=0;t!==null&&(n=t.retryLane),Lc(e,n)}function _m(e,t){var n=0;switch(e.tag){case 13:var{stateNode:r,memoizedState:l}=e;l!==null&&(n=l.retryLane);break;case 19:r=e.stateNode;break;default:throw Error(y(314))}r!==null&&r.delete(t),Lc(e,n)}function Dc(e,t){return is(e,t)}function Pm(e,t,n,r){this.tag=e,this.key=n,this.sibling=this.child=this.return=this.stateNode=this.type=this.elementType=null,this.index=0,this.ref=null,this.pendingProps=t,this.dependencies=this.memoizedState=this.updateQueue=this.memoizedProps=null,this.mode=r,this.subtreeFlags=this.flags=0,this.deletions=null,this.childLanes=this.lanes=0,this.alternate=null}function Se(e,t,n,r){return new Pm(e,t,n,r)}function au(e){return e=e.prototype,!(!e||!e.isReactComponent)}function Tm(e){if(typeof e==="function")return au(e)?1:0;if(e!==void 0&&e!==null){if(e=e.$$typeof,e===Pi)return 11;if(e===Ti)return 14}return 2}function dt(e,t){var n=e.alternate;return n===null?(n=Se(e.tag,t,e.key,e.mode),n.elementType=e.elementType,n.type=e.type,n.stateNode=e.stateNode,n.alternate=e,e.alternate=n):(n.pendingProps=t,n.type=e.type,n.flags=0,n.subtreeFlags=0,n.deletions=null),n.flags=e.flags&14680064,n.childLanes=e.childLanes,n.lanes=e.lanes,n.child=e.child,n.memoizedProps=e.memoizedProps,n.memoizedState=e.memoizedState,n.updateQueue=e.updateQueue,t=e.dependencies,n.dependencies=t===null?null:{lanes:t.lanes,firstContext:t.firstContext},n.sibling=e.sibling,n.index=e.index,n.ref=e.ref,n}function nl(e,t,n,r,l,o){var i=2;if(r=e,typeof e==="function")au(e)&&(i=1);else if(typeof e==="string")i=5;else e:switch(e){case Ht:return Tt(n.children,l,o,t);case _i:i=8,l|=8;break;case Ro:return e=Se(12,n,t,l|2),e.elementType=Ro,e.lanes=o,e;case Lo:return e=Se(13,n,t,l),e.elementType=Lo,e.lanes=o,e;case Io:return e=Se(19,n,t,l),e.elementType=Io,e.lanes=o,e;case Wa:return Ul(n,l,o,t);default:if(typeof e==="object"&&e!==null)switch(e.$$typeof){case Ha:i=10;break e;case Ba:i=9;break e;case Pi:i=11;break e;case Ti:i=14;break e;case be:i=16,r=null;break e}throw Error(y(130,e==null?e:typeof e,""))}return t=Se(i,n,t,l),t.elementType=e,t.type=r,t.lanes=o,t}function Tt(e,t,n,r){return e=Se(7,e,r,t),e.lanes=n,e}function Ul(e,t,n,r){return e=Se(22,e,r,t),e.elementType=Wa,e.lanes=n,e.stateNode={isHidden:!1},e}function Po(e,t,n){return e=Se(6,e,null,t),e.lanes=n,e}function To(e,t,n){return t=Se(4,e.children!==null?e.children:[],e.key,t),t.lanes=n,t.stateNode={containerInfo:e.containerInfo,pendingChildren:null,implementation:e.implementation},t}function zm(e,t,n,r,l){this.tag=t,this.containerInfo=e,this.finishedWork=this.pingCache=this.current=this.pendingChildren=null,this.timeoutHandle=-1,this.callbackNode=this.pendingContext=this.context=null,this.callbackPriority=0,this.eventTimes=fo(0),this.expirationTimes=fo(-1),this.entangledLanes=this.finishedLanes=this.mutableReadLanes=this.expiredLanes=this.pingedLanes=this.suspendedLanes=this.pendingLanes=0,this.entanglements=fo(0),this.identifierPrefix=r,this.onRecoverableError=l,this.mutableSourceEagerHydrationData=null}function su(e,t,n,r,l,o,i,u,a){return e=new zm(e,t,n,u,a),t===1?(t=1,o===!0&&(t|=8)):t=0,o=Se(3,null,null,t),e.current=o,o.stateNode=e,o.memoizedState={element:r,isDehydrated:n,cache:null,transitions:null,pendingSuspenseBoundaries:null},Xi(o),e}function Rm(e,t,n){var r=3<arguments.length&&arguments[3]!==void 0?arguments[3]:null;return{$$typeof:Vt,key:r==null?null:""+r,children:e,containerInfo:t,implementation:n}}function Oc(e){if(!e)return mt;e=e._reactInternals;e:{if(Ft(e)!==e||e.tag!==1)throw Error(y(170));var t=e;do{switch(t.tag){case 3:t=t.stateNode.context;break e;case 1:if(de(t.type)){t=t.stateNode.__reactInternalMemoizedMergedChildContext;break e}}t=t.return}while(t!==null);throw Error(y(171))}if(e.tag===1){var n=e.type;if(de(n))return Os(e,n,t)}return t}function Fc(e,t,n,r,l,o,i,u,a){return e=su(n,r,!0,e,l,o,i,u,a),e.context=Oc(null),n=e.current,r=ie(),l=ft(n),o=Ke(r,l),o.callback=t!==void 0&&t!==null?t:null,st(n,o,l),e.current.lanes=l,or(e,l,r),pe(e,r),e}function Al(e,t,n,r){var l=t.current,o=ie(),i=ft(l);return n=Oc(n),t.context===null?t.context=n:t.pendingContext=n,t=Ke(o,i),t.payload={element:e},r=r===void 0?null:r,r!==null&&(t.callback=r),e=st(l,t,i),e!==null&&(Le(e,l,i,o),Jr(e,l,i)),i}function _l(e){if(e=e.current,!e.child)return null;switch(e.child.tag){case 5:return e.child.stateNode;default:return e.child.stateNode}}function Ua(e,t){if(e=e.memoizedState,e!==null&&e.dehydrated!==null){var n=e.retryLane;e.retryLane=n!==0&&n<t?n:t}}function cu(e,t){Ua(e,t),(e=e.alternate)&&Ua(e,t)}function Lm(){return null}function fu(e){this._internalRoot=e}function $l(e){this._internalRoot=e}function du(e){return!(!e||e.nodeType!==1&&e.nodeType!==9&&e.nodeType!==11)}function Vl(e){return!(!e||e.nodeType!==1&&e.nodeType!==9&&e.nodeType!==11&&(e.nodeType!==8||e.nodeValue!==" react-mount-point-unstable "))}function Aa(){}function Im(e,t,n,r,l){if(l){if(typeof r==="function"){var o=r;r=function(){var f=_l(i);o.call(f)}}var i=Fc(t,r,e,0,null,!1,!1,"",Aa);return e._reactRootContainer=i,e[Ye]=i.current,Jn(e.nodeType===8?e.parentNode:e),Dt(),i}for(;l=e.lastChild;)e.removeChild(l);if(typeof r==="function"){var u=r;r=function(){var f=_l(a);u.call(f)}}var a=su(e,0,!1,null,null,!1,!1,"",Aa);return e._reactRootContainer=a,e[Ye]=a.current,Jn(e.nodeType===8?e.parentNode:e),Dt(function(){Al(t,a,n,r)}),a}function Hl(e,t,n,r,l){var o=n._reactRootContainer;if(o){var i=o;if(typeof l==="function"){var u=l;l=function(){var a=_l(i);u.call(a)}}Al(t,i,e,l)}else i=Im(n,t,e,l,r);return _l(i)}var $a,M,Va,Bn,Xe,zo,Fd,Fu,Mu,j,Ci,Je,Lr,Vt,Ht,_i,Ro,Ha,Ba,Pi,Lo,Io,Ti,be,Wa,Uu,V,uo,ao=!1,_n,Dr,Za,Dn,Bd,Wd,Ho=null,Bo=null,bt=null,en=null,co=!1,Wo=!1,St,On=!1,ll=null,ol=!1,Qo=null,Kd,is,Qu,Zd,Jd,Q,qd,Ri,us,il,jd,as,Pl=null,Ue=null,Re,ep,tp,Or=64,Fr=4194304,R=0,fs,Ii,ds,ps,ms,Xo=!1,Mr,ot=null,it=null,ut=null,Kn,Xn,tt,ip,tn,al=!0,sl=null,rt=null,Oi=null,Yr=null,dn,Fi,ir,fp,po,mo,Sn,Tl,Gu,dp,pp,mp,ho,hp,vp,yp,gp,kp,Zu,wp,Sp,xp,Ep,Np,_p,Ju,Pp,Tp,zp,Rp,Lp,Ip,Dp,Ui,Fn=null,Op,gs,qu,ju=!1,Bt=!1,Up,Mn=null,Gn=null,xs=!1,Tn,zn,Zr,Ie,Xp,Wt=null,Go=null,Un=null,Zo=!1,Qt,vo,_s,Ps,Ts,zs,Rs,Ls,la,Ln,Jo,qo,Rn,In,Yp,$r,Gp,Zp,jo=null,bo=null,ti,Jp,aa,qp,pn,Me,jn,Ye,ni,bp,em,ri,Xt=-1,mt,re,fe,zt,Be=null,Il=!1,wo=!1,Yt,Gt=0,ml=null,hl=0,ke,we=0,Rt=null,We=1,Qe="",ve=null,he=null,F=!1,ze=null,nm,an,Vs,vl,yl=null,Zt=null,Bi=null,Nt=null,et=!1,ar,Ae,bn,er,A,So,qr,xo,Lt=0,$=null,X=null,G=null,wl=!1,An=!1,tr=0,rm=0,Sl,um,am,sm,Ol,cm,fm,ce=!1,di,gc,mi,kc,wc,Qr=!1,ne=!1,vm,x=null,za=!1,J=null,Te=!1,km,xl,nu,xe,z=0,Z=null,K=null,q=0,me=0,qt,Y=0,lr=null,It=0,Ml=0,ru=0,Vn=null,se=null,lu=0,fn=1/0,He=null,Cl=!1,ki=null,ct=null,Kr=!1,lt=null,El=0,Hn=0,wi=null,el=-1,tl=0,Ic,Mc,Dm,En,Om,$t,Uc,Ac=function(e,t){var n=2<arguments.length&&arguments[2]!==void 0?arguments[2]:null;if(!du(t))throw Error(y(200));return Rm(e,t,null,n)},$c=function(e,t){if(!du(e))throw Error(y(299));var n=!1,r="",l=Mc;return t!==null&&t!==void 0&&(t.unstable_strictMode===!0&&(n=!0),t.identifierPrefix!==void 0&&(r=t.identifierPrefix),t.onRecoverableError!==void 0&&(l=t.onRecoverableError)),t=su(e,1,!1,null,null,n,!1,r,l),e[Ye]=t.current,Jn(e.nodeType===8?e.parentNode:e),new fu(t)},Vc=function(e){if(e==null)return null;if(e.nodeType===1)return e;var t=e._reactInternals;if(t===void 0){if(typeof e.render==="function")throw Error(y(188));throw e=Object.keys(e).join(","),Error(y(268,e))}return e=ls(t),e=e===null?null:e.stateNode,e},Hc=function(e){return Dt(e)},Bc=function(e,t,n){if(!Vl(t))throw Error(y(200));return Hl(null,e,t,!0,n)},Wc=function(e,t,n){if(!du(e))throw Error(y(405));var r=n!=null&&n.hydratedSources||null,l=!1,o="",i=Mc;if(n!==null&&n!==void 0&&(n.unstable_strictMode===!0&&(l=!0),n.identifierPrefix!==void 0&&(o=n.identifierPrefix),n.onRecoverableError!==void 0&&(i=n.onRecoverableError)),t=Fc(t,null,e,1,n!=null?n:null,l,!1,o,i),e[Ye]=t.current,Jn(e),r)for(e=0;e<r.length;e++)n=r[e],l=n._getVersion,l=l(n._source),t.mutableSourceEagerHydrationData==null?t.mutableSourceEagerHydrationData=[n,l]:t.mutableSourceEagerHydrationData.push(n,l);return new $l(t)},Qc=function(e,t,n){if(!Vl(t))throw Error(y(200));return Hl(null,e,t,!1,n)},Kc=function(e){if(!Vl(e))throw Error(y(40));return e._reactRootContainer?(Dt(function(){Hl(null,null,e,!1,function(){e._reactRootContainer=null,e[Ye]=null})}),!0):!1},Xc,Yc=function(e,t,n,r){if(!Vl(n))throw Error(y(200));if(e==null||e._reactInternals===void 0)throw Error(y(38));return Hl(e,t,n,!1,r)},Gc="18.3.1-next-f1338f8080-20240426";var Zc=vf(()=>{$a=Ve(kt(),1),M=Ve(Ou(),1);Va=new Set,Bn={};Xe=!(typeof window>"u"||typeof window.document>"u"||typeof window.document.createElement>"u"),zo=Object.prototype.hasOwnProperty,Fd=/^[:A-Z_a-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u02FF\u0370-\u037D\u037F-\u1FFF\u200C-\u200D\u2070-\u218F\u2C00-\u2FEF\u3001-\uD7FF\uF900-\uFDCF\uFDF0-\uFFFD][:A-Z_a-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u02FF\u0370-\u037D\u037F-\u1FFF\u200C-\u200D\u2070-\u218F\u2C00-\u2FEF\u3001-\uD7FF\uF900-\uFDCF\uFDF0-\uFFFD\-.0-9\u00B7\u0300-\u036F\u203F-\u2040]*$/,Fu={},Mu={};j={};"children dangerouslySetInnerHTML defaultValue defaultChecked innerHTML suppressContentEditableWarning suppressHydrationWarning style".split(" ").forEach(function(e){j[e]=new ue(e,0,!1,e,null,!1,!1)});[["acceptCharset","accept-charset"],["className","class"],["htmlFor","for"],["httpEquiv","http-equiv"]].forEach(function(e){var t=e[0];j[t]=new ue(t,1,!1,e[1],null,!1,!1)});["contentEditable","draggable","spellCheck","value"].forEach(function(e){j[e]=new ue(e,2,!1,e.toLowerCase(),null,!1,!1)});["autoReverse","externalResourcesRequired","focusable","preserveAlpha"].forEach(function(e){j[e]=new ue(e,2,!1,e,null,!1,!1)});"allowFullScreen async autoFocus autoPlay controls default defer disabled disablePictureInPicture disableRemotePlayback formNoValidate hidden loop noModule noValidate open playsInline readOnly required reversed scoped seamless itemScope".split(" ").forEach(function(e){j[e]=new ue(e,3,!1,e.toLowerCase(),null,!1,!1)});["checked","multiple","muted","selected"].forEach(function(e){j[e]=new ue(e,3,!0,e,null,!1,!1)});["capture","download"].forEach(function(e){j[e]=new ue(e,4,!1,e,null,!1,!1)});["cols","rows","size","span"].forEach(function(e){j[e]=new ue(e,6,!1,e,null,!1,!1)});["rowSpan","start"].forEach(function(e){j[e]=new ue(e,5,!1,e.toLowerCase(),null,!1,!1)});Ci=/[\-:]([a-z])/g;"accent-height alignment-baseline arabic-form baseline-shift cap-height clip-path clip-rule color-interpolation color-interpolation-filters color-profile color-rendering dominant-baseline enable-background fill-opacity fill-rule flood-color flood-opacity font-family font-size font-size-adjust font-stretch font-style font-variant font-weight glyph-name glyph-orientation-horizontal glyph-orientation-vertical horiz-adv-x horiz-origin-x image-rendering letter-spacing lighting-color marker-end marker-mid marker-start overline-position overline-thickness paint-order panose-1 pointer-events rendering-intent shape-rendering stop-color stop-opacity strikethrough-position strikethrough-thickness stroke-dasharray stroke-dashoffset stroke-linecap stroke-linejoin stroke-miterlimit stroke-opacity stroke-width text-anchor text-decoration text-rendering underline-position underline-thickness unicode-bidi unicode-range units-per-em v-alphabetic v-hanging v-ideographic v-mathematical vector-effect vert-adv-y vert-origin-x vert-origin-y word-spacing writing-mode xmlns:xlink x-height".split(" ").forEach(function(e){var t=e.replace(Ci,Ei);j[t]=new ue(t,1,!1,e,null,!1,!1)});"xlink:actuate xlink:arcrole xlink:role xlink:show xlink:title xlink:type".split(" ").forEach(function(e){var t=e.replace(Ci,Ei);j[t]=new ue(t,1,!1,e,"http://www.w3.org/1999/xlink",!1,!1)});["xml:base","xml:lang","xml:space"].forEach(function(e){var t=e.replace(Ci,Ei);j[t]=new ue(t,1,!1,e,"http://www.w3.org/XML/1998/namespace",!1,!1)});["tabIndex","crossOrigin"].forEach(function(e){j[e]=new ue(e,1,!1,e.toLowerCase(),null,!1,!1)});j.xlinkHref=new ue("xlinkHref",1,!1,"xlink:href","http://www.w3.org/1999/xlink",!0,!1);["src","href","action","formAction"].forEach(function(e){j[e]=new ue(e,1,!1,e.toLowerCase(),null,!0,!0)});Je=$a.__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED,Lr=Symbol.for("react.element"),Vt=Symbol.for("react.portal"),Ht=Symbol.for("react.fragment"),_i=Symbol.for("react.strict_mode"),Ro=Symbol.for("react.profiler"),Ha=Symbol.for("react.provider"),Ba=Symbol.for("react.context"),Pi=Symbol.for("react.forward_ref"),Lo=Symbol.for("react.suspense"),Io=Symbol.for("react.suspense_list"),Ti=Symbol.for("react.memo"),be=Symbol.for("react.lazy"),Wa=Symbol.for("react.offscreen"),Uu=Symbol.iterator;V=Object.assign;_n=Array.isArray;Za=function(e){return typeof MSApp<"u"&&MSApp.execUnsafeLocalFunction?function(t,n,r,l){MSApp.execUnsafeLocalFunction(function(){return e(t,n,r,l)})}:e}(function(e,t){if(e.namespaceURI!=="http://www.w3.org/2000/svg"||"innerHTML"in e)e.innerHTML=t;else{Dr=Dr||document.createElement("div"),Dr.innerHTML="<svg>"+t.valueOf().toString()+"</svg>";for(t=Dr.firstChild;e.firstChild;)e.removeChild(e.firstChild);for(;t.firstChild;)e.appendChild(t.firstChild)}});Dn={animationIterationCount:!0,aspectRatio:!0,borderImageOutset:!0,borderImageSlice:!0,borderImageWidth:!0,boxFlex:!0,boxFlexGroup:!0,boxOrdinalGroup:!0,columnCount:!0,columns:!0,flex:!0,flexGrow:!0,flexPositive:!0,flexShrink:!0,flexNegative:!0,flexOrder:!0,gridArea:!0,gridRow:!0,gridRowEnd:!0,gridRowSpan:!0,gridRowStart:!0,gridColumn:!0,gridColumnEnd:!0,gridColumnSpan:!0,gridColumnStart:!0,fontWeight:!0,lineClamp:!0,lineHeight:!0,opacity:!0,order:!0,orphans:!0,tabSize:!0,widows:!0,zIndex:!0,zoom:!0,fillOpacity:!0,floodOpacity:!0,stopOpacity:!0,strokeDasharray:!0,strokeDashoffset:!0,strokeMiterlimit:!0,strokeOpacity:!0,strokeWidth:!0},Bd=["Webkit","ms","Moz","O"];Object.keys(Dn).forEach(function(e){Bd.forEach(function(t){t=t+e.charAt(0).toUpperCase()+e.substring(1),Dn[t]=Dn[e]})});Wd=V({menuitem:!0},{area:!0,base:!0,br:!0,col:!0,embed:!0,hr:!0,img:!0,input:!0,keygen:!0,link:!0,meta:!0,param:!0,source:!0,track:!0,wbr:!0});if(Xe)try{St={},Object.defineProperty(St,"passive",{get:function(){Wo=!0}}),window.addEventListener("test",St,St),window.removeEventListener("test",St,St)}catch(e){Wo=!1}Kd={onError:function(e){On=!0,ll=e}};is=M.unstable_scheduleCallback,Qu=M.unstable_cancelCallback,Zd=M.unstable_shouldYield,Jd=M.unstable_requestPaint,Q=M.unstable_now,qd=M.unstable_getCurrentPriorityLevel,Ri=M.unstable_ImmediatePriority,us=M.unstable_UserBlockingPriority,il=M.unstable_NormalPriority,jd=M.unstable_LowPriority,as=M.unstable_IdlePriority;Re=Math.clz32?Math.clz32:np,ep=Math.log,tp=Math.LN2;Mr=[],Kn=new Map,Xn=new Map,tt=[],ip="mousedown mouseup touchcancel touchend touchstart auxclick dblclick pointercancel pointerdown pointerup dragend dragstart drop compositionend compositionstart keydown keypress keyup input textInput copy cut paste click change contextmenu reset submit".split(" ");tn=Je.ReactCurrentBatchConfig;dn={eventPhase:0,bubbles:0,cancelable:0,timeStamp:function(e){return e.timeStamp||Date.now()},defaultPrevented:0,isTrusted:0},Fi=ye(dn),ir=V({},dn,{view:0,detail:0}),fp=ye(ir),Tl=V({},ir,{screenX:0,screenY:0,clientX:0,clientY:0,pageX:0,pageY:0,ctrlKey:0,shiftKey:0,altKey:0,metaKey:0,getModifierState:Mi,button:0,buttons:0,relatedTarget:function(e){return e.relatedTarget===void 0?e.fromElement===e.srcElement?e.toElement:e.fromElement:e.relatedTarget},movementX:function(e){if("movementX"in e)return e.movementX;return e!==Sn&&(Sn&&e.type==="mousemove"?(po=e.screenX-Sn.screenX,mo=e.screenY-Sn.screenY):mo=po=0,Sn=e),po},movementY:function(e){return"movementY"in e?e.movementY:mo}}),Gu=ye(Tl),dp=V({},Tl,{dataTransfer:0}),pp=ye(dp),mp=V({},ir,{relatedTarget:0}),ho=ye(mp),hp=V({},dn,{animationName:0,elapsedTime:0,pseudoElement:0}),vp=ye(hp),yp=V({},dn,{clipboardData:function(e){return"clipboardData"in e?e.clipboardData:window.clipboardData}}),gp=ye(yp),kp=V({},dn,{data:0}),Zu=ye(kp),wp={Esc:"Escape",Spacebar:" ",Left:"ArrowLeft",Up:"ArrowUp",Right:"ArrowRight",Down:"ArrowDown",Del:"Delete",Win:"OS",Menu:"ContextMenu",Apps:"ContextMenu",Scroll:"ScrollLock",MozPrintableKey:"Unidentified"},Sp={8:"Backspace",9:"Tab",12:"Clear",13:"Enter",16:"Shift",17:"Control",18:"Alt",19:"Pause",20:"CapsLock",27:"Escape",32:" ",33:"PageUp",34:"PageDown",35:"End",36:"Home",37:"ArrowLeft",38:"ArrowUp",39:"ArrowRight",40:"ArrowDown",45:"Insert",46:"Delete",112:"F1",113:"F2",114:"F3",115:"F4",116:"F5",117:"F6",118:"F7",119:"F8",120:"F9",121:"F10",122:"F11",123:"F12",144:"NumLock",145:"ScrollLock",224:"Meta"},xp={Alt:"altKey",Control:"ctrlKey",Meta:"metaKey",Shift:"shiftKey"};Ep=V({},ir,{key:function(e){if(e.key){var t=wp[e.key]||e.key;if(t!=="Unidentified")return t}return e.type==="keypress"?(e=Gr(e),e===13?"Enter":String.fromCharCode(e)):e.type==="keydown"||e.type==="keyup"?Sp[e.keyCode]||"Unidentified":""},code:0,location:0,ctrlKey:0,shiftKey:0,altKey:0,metaKey:0,repeat:0,locale:0,getModifierState:Mi,charCode:function(e){return e.type==="keypress"?Gr(e):0},keyCode:function(e){return e.type==="keydown"||e.type==="keyup"?e.keyCode:0},which:function(e){return e.type==="keypress"?Gr(e):e.type==="keydown"||e.type==="keyup"?e.keyCode:0}}),Np=ye(Ep),_p=V({},Tl,{pointerId:0,width:0,height:0,pressure:0,tangentialPressure:0,tiltX:0,tiltY:0,twist:0,pointerType:0,isPrimary:0}),Ju=ye(_p),Pp=V({},ir,{touches:0,targetTouches:0,changedTouches:0,altKey:0,metaKey:0,ctrlKey:0,shiftKey:0,getModifierState:Mi}),Tp=ye(Pp),zp=V({},dn,{propertyName:0,elapsedTime:0,pseudoElement:0}),Rp=ye(zp),Lp=V({},Tl,{deltaX:function(e){return"deltaX"in e?e.deltaX:("wheelDeltaX"in e)?-e.wheelDeltaX:0},deltaY:function(e){return"deltaY"in e?e.deltaY:("wheelDeltaY"in e)?-e.wheelDeltaY:("wheelDelta"in e)?-e.wheelDelta:0},deltaZ:0,deltaMode:0}),Ip=ye(Lp),Dp=[9,13,27,32],Ui=Xe&&"CompositionEvent"in window;Xe&&"documentMode"in document&&(Fn=document.documentMode);Op=Xe&&"TextEvent"in window&&!Fn,gs=Xe&&(!Ui||Fn&&8<Fn&&11>=Fn),qu=String.fromCharCode(32);Up={color:!0,date:!0,datetime:!0,"datetime-local":!0,email:!0,month:!0,number:!0,password:!0,range:!0,search:!0,tel:!0,text:!0,time:!0,url:!0,week:!0};if(Xe){if(Xe){if(zn="oninput"in document,!zn)Zr=document.createElement("div"),Zr.setAttribute("oninput","return;"),zn=typeof Zr.oninput==="function";Tn=zn}else Tn=!1;xs=Tn&&(!document.documentMode||9<document.documentMode)}Ie=typeof Object.is==="function"?Object.is:Qp;Xp=Xe&&"documentMode"in document&&11>=document.documentMode;Qt={animationend:Ar("Animation","AnimationEnd"),animationiteration:Ar("Animation","AnimationIteration"),animationstart:Ar("Animation","AnimationStart"),transitionend:Ar("Transition","TransitionEnd")},vo={},_s={};Xe&&(_s=document.createElement("div").style,("AnimationEvent"in window)||(delete Qt.animationend.animation,delete Qt.animationiteration.animation,delete Qt.animationstart.animation),("TransitionEvent"in window)||delete Qt.transitionend.transition);Ps=Rl("animationend"),Ts=Rl("animationiteration"),zs=Rl("animationstart"),Rs=Rl("transitionend"),Ls=new Map,la="abort auxClick cancel canPlay canPlayThrough click close contextMenu copy cut drag dragEnd dragEnter dragExit dragLeave dragOver dragStart drop durationChange emptied encrypted ended error gotPointerCapture input invalid keyDown keyPress keyUp load loadedData loadedMetadata loadStart lostPointerCapture mouseDown mouseMove mouseOut mouseOver mouseUp paste pause play playing pointerCancel pointerDown pointerMove pointerOut pointerOver pointerUp progress rateChange reset resize seeked seeking stalled submit suspend timeUpdate touchCancel touchEnd touchStart volumeChange scroll toggle touchMove waiting wheel".split(" ");for(Rn=0;Rn<la.length;Rn++)Ln=la[Rn],Jo=Ln.toLowerCase(),qo=Ln[0].toUpperCase()+Ln.slice(1),ht(Jo,"on"+qo);ht(Ps,"onAnimationEnd");ht(Ts,"onAnimationIteration");ht(zs,"onAnimationStart");ht("dblclick","onDoubleClick");ht("focusin","onFocus");ht("focusout","onBlur");ht(Rs,"onTransitionEnd");ln("onMouseEnter",["mouseout","mouseover"]);ln("onMouseLeave",["mouseout","mouseover"]);ln("onPointerEnter",["pointerout","pointerover"]);ln("onPointerLeave",["pointerout","pointerover"]);Ot("onChange","change click focusin focusout input keydown keyup selectionchange".split(" "));Ot("onSelect","focusout contextmenu dragend focusin keydown keyup mousedown mouseup selectionchange".split(" "));Ot("onBeforeInput",["compositionend","keypress","textInput","paste"]);Ot("onCompositionEnd","compositionend focusout keydown keypress keyup mousedown".split(" "));Ot("onCompositionStart","compositionstart focusout keydown keypress keyup mousedown".split(" "));Ot("onCompositionUpdate","compositionupdate focusout keydown keypress keyup mousedown".split(" "));In="abort canplay canplaythrough durationchange emptied encrypted ended error loadeddata loadedmetadata loadstart pause play playing progress ratechange resize seeked seeking stalled suspend timeupdate volumechange waiting".split(" "),Yp=new Set("cancel close invalid load scroll toggle".split(" ").concat(In));$r="_reactListening"+Math.random().toString(36).slice(2);Gp=/\r\n?/g,Zp=/\u0000|\uFFFD/g;ti=typeof setTimeout==="function"?setTimeout:void 0,Jp=typeof clearTimeout==="function"?clearTimeout:void 0,aa=typeof Promise==="function"?Promise:void 0,qp=typeof queueMicrotask==="function"?queueMicrotask:typeof aa<"u"?function(e){return aa.resolve(null).then(e).catch(jp)}:ti;pn=Math.random().toString(36).slice(2),Me="__reactFiber$"+pn,jn="__reactProps$"+pn,Ye="__reactContainer$"+pn,ni="__reactEvents$"+pn,bp="__reactListeners$"+pn,em="__reactHandles$"+pn;ri=[];mt={},re=vt(mt),fe=vt(!1),zt=mt;Yt=[],ke=[];nm=Je.ReactCurrentBatchConfig;an=$s(!0),Vs=$s(!1),vl=vt(null);ar={},Ae=vt(ar),bn=vt(ar),er=vt(ar);A=vt(0);So=[];qr=Je.ReactCurrentDispatcher,xo=Je.ReactCurrentBatchConfig;Sl={readContext:Ce,useCallback:ee,useContext:ee,useEffect:ee,useImperativeHandle:ee,useInsertionEffect:ee,useLayoutEffect:ee,useMemo:ee,useReducer:ee,useRef:ee,useState:ee,useDebugValue:ee,useDeferredValue:ee,useTransition:ee,useMutableSource:ee,useSyncExternalStore:ee,useId:ee,unstable_isNewReconciler:!1},um={readContext:Ce,useCallback:function(e,t){return Fe().memoizedState=[e,t===void 0?null:t],e},useContext:Ce,useEffect:ga,useImperativeHandle:function(e,t,n){return n=n!==null&&n!==void 0?n.concat([e]):null,jr(4194308,4,ec.bind(null,t,e),n)},useLayoutEffect:function(e,t){return jr(4194308,4,e,t)},useInsertionEffect:function(e,t){return jr(4,2,e,t)},useMemo:function(e,t){var n=Fe();return t=t===void 0?null:t,e=e(),n.memoizedState=[e,t],e},useReducer:function(e,t,n){var r=Fe();return t=n!==void 0?n(t):t,r.memoizedState=r.baseState=t,e={pending:null,interleaved:null,lanes:0,dispatch:null,lastRenderedReducer:e,lastRenderedState:t},r.queue=e,e=e.dispatch=om.bind(null,$,e),[r.memoizedState,e]},useRef:function(e){var t=Fe();return e={current:e},t.memoizedState=e},useState:ya,useDebugValue:eu,useDeferredValue:function(e){return Fe().memoizedState=e},useTransition:function(){var e=ya(!1),t=e[0];return e=lm.bind(null,e[1]),Fe().memoizedState=e,[t,e]},useMutableSource:function(){},useSyncExternalStore:function(e,t,n){var r=$,l=Fe();if(F){if(n===void 0)throw Error(y(407));n=n()}else{if(n=t(),Z===null)throw Error(y(349));(Lt&30)!==0||Xs(r,t,n)}l.memoizedState=n;var o={value:n,getSnapshot:t};return l.queue=o,ga(Gs.bind(null,r,o,e),[e]),r.flags|=2048,rr(9,Ys.bind(null,r,o,n,t),void 0,null),n},useId:function(){var e=Fe(),t=Z.identifierPrefix;if(F){var n=Qe,r=We;n=(r&~(1<<32-Re(r)-1)).toString(32)+n,t=":"+t+"R"+n,n=tr++,0<n&&(t+="H"+n.toString(32)),t+=":"}else n=rm++,t=":"+t+"r"+n.toString(32)+":";return e.memoizedState=t},unstable_isNewReconciler:!1},am={readContext:Ce,useCallback:nc,useContext:Ce,useEffect:bi,useImperativeHandle:tc,useInsertionEffect:js,useLayoutEffect:bs,useMemo:rc,useReducer:Co,useRef:qs,useState:function(){return Co(nr)},useDebugValue:eu,useDeferredValue:function(e){var t=Ee();return lc(t,X.memoizedState,e)},useTransition:function(){var e=Co(nr)[0],t=Ee().memoizedState;return[e,t]},useMutableSource:Qs,useSyncExternalStore:Ks,useId:oc,unstable_isNewReconciler:!1},sm={readContext:Ce,useCallback:nc,useContext:Ce,useEffect:bi,useImperativeHandle:tc,useInsertionEffect:js,useLayoutEffect:bs,useMemo:rc,useReducer:Eo,useRef:qs,useState:function(){return Eo(nr)},useDebugValue:eu,useDeferredValue:function(e){var t=Ee();return X===null?t.memoizedState=e:lc(t,X.memoizedState,e)},useTransition:function(){var e=Eo(nr)[0],t=Ee().memoizedState;return[e,t]},useMutableSource:Qs,useSyncExternalStore:Ks,useId:oc,unstable_isNewReconciler:!1};Ol={isMounted:function(e){return(e=e._reactInternals)?Ft(e)===e:!1},enqueueSetState:function(e,t,n){e=e._reactInternals;var r=ie(),l=ft(e),o=Ke(r,l);o.payload=t,n!==void 0&&n!==null&&(o.callback=n),t=st(e,o,l),t!==null&&(Le(t,e,l,r),Jr(t,e,l))},enqueueReplaceState:function(e,t,n){e=e._reactInternals;var r=ie(),l=ft(e),o=Ke(r,l);o.tag=1,o.payload=t,n!==void 0&&n!==null&&(o.callback=n),t=st(e,o,l),t!==null&&(Le(t,e,l,r),Jr(t,e,l))},enqueueForceUpdate:function(e,t){e=e._reactInternals;var n=ie(),r=ft(e),l=Ke(n,r);l.tag=2,t!==void 0&&t!==null&&(l.callback=t),t=st(e,l,r),t!==null&&(Le(t,e,r,n),Jr(t,e,r))}};cm=typeof WeakMap==="function"?WeakMap:Map;fm=Je.ReactCurrentOwner;di={dehydrated:null,treeContext:null,retryLane:0};gc=function(e,t){for(var n=t.child;n!==null;){if(n.tag===5||n.tag===6)e.appendChild(n.stateNode);else if(n.tag!==4&&n.child!==null){n.child.return=n,n=n.child;continue}if(n===t)break;for(;n.sibling===null;){if(n.return===null||n.return===t)return;n=n.return}n.sibling.return=n.return,n=n.sibling}};mi=function(){};kc=function(e,t,n,r){var l=e.memoizedProps;if(l!==r){e=t.stateNode,_t(Ae.current);var o=null;switch(n){case"input":l=Oo(e,l),r=Oo(e,r),o=[];break;case"select":l=V({},l,{value:void 0}),r=V({},r,{value:void 0}),o=[];break;case"textarea":l=Uo(e,l),r=Uo(e,r),o=[];break;default:typeof l.onClick!=="function"&&typeof r.onClick==="function"&&(e.onclick=fl)}$o(n,r);var i;n=null;for(f in l)if(!r.hasOwnProperty(f)&&l.hasOwnProperty(f)&&l[f]!=null)if(f==="style"){var u=l[f];for(i in u)u.hasOwnProperty(i)&&(n||(n={}),n[i]="")}else f!=="dangerouslySetInnerHTML"&&f!=="children"&&f!=="suppressContentEditableWarning"&&f!=="suppressHydrationWarning"&&f!=="autoFocus"&&(Bn.hasOwnProperty(f)?o||(o=[]):(o=o||[]).push(f,null));for(f in r){var a=r[f];if(u=l!=null?l[f]:void 0,r.hasOwnProperty(f)&&a!==u&&(a!=null||u!=null))if(f==="style")if(u){for(i in u)!u.hasOwnProperty(i)||a&&a.hasOwnProperty(i)||(n||(n={}),n[i]="");for(i in a)a.hasOwnProperty(i)&&u[i]!==a[i]&&(n||(n={}),n[i]=a[i])}else n||(o||(o=[]),o.push(f,n)),n=a;else f==="dangerouslySetInnerHTML"?(a=a?a.__html:void 0,u=u?u.__html:void 0,a!=null&&u!==a&&(o=o||[]).push(f,a)):f==="children"?typeof a!=="string"&&typeof a!=="number"||(o=o||[]).push(f,""+a):f!=="suppressContentEditableWarning"&&f!=="suppressHydrationWarning"&&(Bn.hasOwnProperty(f)?(a!=null&&f==="onScroll"&&I("scroll",e),o||u===a||(o=[])):(o=o||[]).push(f,a))}n&&(o=o||[]).push("style",n);var f=o;if(t.updateQueue=f)t.flags|=4}};wc=function(e,t,n,r){n!==r&&(t.flags|=4)};vm=typeof WeakSet==="function"?WeakSet:Set;km=Math.ceil,xl=Je.ReactCurrentDispatcher,nu=Je.ReactCurrentOwner,xe=Je.ReactCurrentBatchConfig,qt=vt(0);Ic=function(e,t,n){if(e!==null)if(e.memoizedProps!==t.pendingProps||fe.current)ce=!0;else{if((e.lanes&n)===0&&(t.flags&128)===0)return ce=!1,pm(e,t,n);ce=(e.flags&131072)!==0?!0:!1}else ce=!1,F&&(t.flags&1048576)!==0&&Ms(t,hl,t.index);switch(t.lanes=0,t.tag){case 2:var r=t.type;br(e,t),e=t.pendingProps;var l=on(t,re.current);nn(t,n),l=qi(null,t,r,e,l,n);var o=ji();return t.flags|=1,typeof l==="object"&&l!==null&&typeof l.render==="function"&&l.$$typeof===void 0?(t.tag=1,t.memoizedState=null,t.updateQueue=null,de(r)?(o=!0,pl(t)):o=!1,t.memoizedState=l.state!==null&&l.state!==void 0?l.state:null,Xi(t),l.updater=Ol,t.stateNode=l,l._reactInternals=t,ai(t,r,e,n),t=fi(null,t,r,!0,o,n)):(t.tag=0,F&&o&&$i(t),oe(null,t,l,n),t=t.child),t;case 16:r=t.elementType;e:{switch(br(e,t),e=t.pendingProps,l=r._init,r=l(r._payload),t.type=r,l=t.tag=Tm(r),e=Pe(r,e),l){case 0:t=ci(null,t,r,e,n);break e;case 1:t=_a(null,t,r,e,n);break e;case 11:t=Ea(null,t,r,e,n);break e;case 14:t=Na(null,t,r,Pe(r.type,e),n);break e}throw Error(y(306,r,""))}return t;case 0:return r=t.type,l=t.pendingProps,l=t.elementType===r?l:Pe(r,l),ci(e,t,r,l,n);case 1:return r=t.type,l=t.pendingProps,l=t.elementType===r?l:Pe(r,l),_a(e,t,r,l,n);case 3:e:{if(hc(t),e===null)throw Error(y(387));r=t.pendingProps,o=t.memoizedState,l=o.element,Bs(e,t),gl(t,r,null,n);var i=t.memoizedState;if(r=i.element,o.isDehydrated)if(o={element:r,isDehydrated:!1,cache:i.cache,pendingSuspenseBoundaries:i.pendingSuspenseBoundaries,transitions:i.transitions},t.updateQueue.baseState=o,t.memoizedState=o,t.flags&256){l=cn(Error(y(423)),t),t=Pa(e,t,r,n,l);break e}else if(r!==l){l=cn(Error(y(424)),t),t=Pa(e,t,r,n,l);break e}else for(he=at(t.stateNode.containerInfo.firstChild),ve=t,F=!0,ze=null,n=Vs(t,null,r,n),t.child=n;n;)n.flags=n.flags&-3|4096,n=n.sibling;else{if(un(),r===l){t=Ze(e,t,n);break e}oe(e,t,r,n)}t=t.child}return t;case 5:return Ws(t),e===null&&oi(t),r=t.type,l=t.pendingProps,o=e!==null?e.memoizedProps:null,i=l.children,ei(r,l)?i=null:o!==null&&ei(r,o)&&(t.flags|=32),mc(e,t),oe(e,t,i,n),t.child;case 6:return e===null&&oi(t),null;case 13:return vc(e,t,n);case 4:return Yi(t,t.stateNode.containerInfo),r=t.pendingProps,e===null?t.child=an(t,null,r,n):oe(e,t,r,n),t.child;case 11:return r=t.type,l=t.pendingProps,l=t.elementType===r?l:Pe(r,l),Ea(e,t,r,l,n);case 7:return oe(e,t,t.pendingProps,n),t.child;case 8:return oe(e,t,t.pendingProps.children,n),t.child;case 12:return oe(e,t,t.pendingProps.children,n),t.child;case 10:e:{if(r=t.type._context,l=t.pendingProps,o=t.memoizedProps,i=l.value,L(vl,r._currentValue),r._currentValue=i,o!==null)if(Ie(o.value,i)){if(o.children===l.children&&!fe.current){t=Ze(e,t,n);break e}}else for(o=t.child,o!==null&&(o.return=t);o!==null;){var u=o.dependencies;if(u!==null){i=o.child;for(var a=u.firstContext;a!==null;){if(a.context===r){if(o.tag===1){a=Ke(-1,n&-n),a.tag=2;var f=o.updateQueue;if(f!==null){f=f.shared;var p=f.pending;p===null?a.next=a:(a.next=p.next,p.next=a),f.pending=a}}o.lanes|=n,a=o.alternate,a!==null&&(a.lanes|=n),ii(o.return,n,t),u.lanes|=n;break}a=a.next}}else if(o.tag===10)i=o.type===t.type?null:o.child;else if(o.tag===18){if(i=o.return,i===null)throw Error(y(341));i.lanes|=n,u=i.alternate,u!==null&&(u.lanes|=n),ii(i,n,t),i=o.sibling}else i=o.child;if(i!==null)i.return=o;else for(i=o;i!==null;){if(i===t){i=null;break}if(o=i.sibling,o!==null){o.return=i.return,i=o;break}i=i.return}o=i}oe(e,t,l.children,n),t=t.child}return t;case 9:return l=t.type,r=t.pendingProps.children,nn(t,n),l=Ce(l),r=r(l),t.flags|=1,oe(e,t,r,n),t.child;case 14:return r=t.type,l=Pe(r,t.pendingProps),l=Pe(r.type,l),Na(e,t,r,l,n);case 15:return dc(e,t,t.type,t.pendingProps,n);case 17:return r=t.type,l=t.pendingProps,l=t.elementType===r?l:Pe(r,l),br(e,t),t.tag=1,de(r)?(e=!0,pl(t)):e=!1,nn(t,n),sc(t,r,l),ai(t,r,l,n),fi(null,t,r,!0,e,n);case 19:return yc(e,t,n);case 22:return pc(e,t,n)}throw Error(y(156,t.tag))};Mc=typeof reportError==="function"?reportError:function(e){console.error(e)};$l.prototype.render=fu.prototype.render=function(e){var t=this._internalRoot;if(t===null)throw Error(y(409));Al(e,t,null,null)};$l.prototype.unmount=fu.prototype.unmount=function(){var e=this._internalRoot;if(e!==null){this._internalRoot=null;var t=e.containerInfo;Dt(function(){Al(null,e,null,null)}),t[Ye]=null}};$l.prototype.unstable_scheduleHydration=function(e){if(e){var t=ps();e={blockedOn:null,target:e,priority:t};for(var n=0;n<tt.length&&t!==0&&t<tt[n].priority;n++);tt.splice(n,0,e),n===0&&hs(e)}};fs=function(e){switch(e.tag){case 3:var t=e.stateNode;if(t.current.memoizedState.isDehydrated){var n=Pn(t.pendingLanes);n!==0&&(Li(t,n|1),pe(t,Q()),(z&6)===0&&(fn=Q()+500,yt()))}break;case 13:Dt(function(){var r=Ge(e,1);if(r!==null){var l=ie();Le(r,e,1,l)}}),cu(e,1)}};Ii=function(e){if(e.tag===13){var t=Ge(e,134217728);if(t!==null){var n=ie();Le(t,e,134217728,n)}cu(e,134217728)}};ds=function(e){if(e.tag===13){var t=ft(e),n=Ge(e,t);if(n!==null){var r=ie();Le(n,e,t,r)}cu(e,t)}};ps=function(){return R};ms=function(e,t){var n=R;try{return R=e,t()}finally{R=n}};Bo=function(e,t,n){switch(t){case"input":if(Fo(e,n),t=n.name,n.type==="radio"&&t!=null){for(n=e;n.parentNode;)n=n.parentNode;n=n.querySelectorAll("input[name="+JSON.stringify(""+t)+'][type="radio"]');for(t=0;t<n.length;t++){var r=n[t];if(r!==e&&r.form===e.form){var l=Ll(r);if(!l)throw Error(y(90));Ka(r),Fo(r,l)}}}break;case"textarea":Ya(e,n);break;case"select":t=n.value,t!=null&&jt(e,!!n.multiple,t,!1)}};es=ou;ts=Dt;Dm={usingClientEntryPoint:!1,Events:[ur,Kt,Ll,ja,ba,ou]},En={findFiberByHostInstance:Et,bundleType:0,version:"18.3.1",rendererPackageName:"react-dom"},Om={bundleType:En.bundleType,version:En.version,rendererPackageName:En.rendererPackageName,rendererConfig:En.rendererConfig,overrideHookState:null,overrideHookStateDeletePath:null,overrideHookStateRenamePath:null,overrideProps:null,overridePropsDeletePath:null,overridePropsRenamePath:null,setErrorHandler:null,setSuspenseHandler:null,scheduleUpdate:null,currentDispatcherRef:Je.ReactCurrentDispatcher,findHostInstanceByFiber:function(e){return e=ls(e),e===null?null:e.stateNode},findFiberByHostInstance:En.findFiberByHostInstance||Lm,findHostInstancesForRefresh:null,scheduleRefresh:null,scheduleRoot:null,setRefreshHandler:null,getCurrentFiber:null,reconcilerVersion:"18.3.1-next-f1338f8080-20240426"};if(typeof __REACT_DEVTOOLS_GLOBAL_HOOK__<"u"){if($t=__REACT_DEVTOOLS_GLOBAL_HOOK__,!$t.isDisabled&&$t.supportsFiber)try{Pl=$t.inject(Om),Ue=$t}catch(e){}}Uc=Dm,Xc=ou});var jc=wr((Ym,qc)=>{Zc();function Jc(){if(typeof __REACT_DEVTOOLS_GLOBAL_HOOK__>"u"||typeof __REACT_DEVTOOLS_GLOBAL_HOOK__.checkDCE!=="function")return;try{__REACT_DEVTOOLS_GLOBAL_HOOK__.checkDCE(Jc)}catch(e){console.error(e)}}Jc(),qc.exports=pu});var bc=wr((Mm)=>{var sr=Ve(jc(),1);Mm.createRoot=sr.createRoot,Mm.hydrateRoot=sr.hydrateRoot;var Fm});var uf=Ve(kt(),1),af=Ve(bc(),1);var ae=Ve(kt(),1);var Wl=Ve(kt(),1);var ef=(e)=>e.replace(/([a-z0-9])([A-Z])/g,"$1-$2").toLowerCase(),Bl=(...e)=>e.filter((t,n,r)=>{return Boolean(t)&&t.trim()!==""&&r.indexOf(t)===n}).join(" ").trim();var cr=Ve(kt(),1);var tf={xmlns:"http://www.w3.org/2000/svg",width:24,height:24,viewBox:"0 0 24 24",fill:"none",stroke:"currentColor",strokeWidth:2,strokeLinecap:"round",strokeLinejoin:"round"};var nf=cr.forwardRef(({color:e="currentColor",size:t=24,strokeWidth:n=2,absoluteStrokeWidth:r,className:l="",children:o,iconNode:i,...u},a)=>{return cr.createElement("svg",{ref:a,...tf,width:t,height:t,stroke:e,strokeWidth:r?Number(n)*24/Number(t):n,className:Bl("lucide",l),...u},[...i.map(([f,p])=>cr.createElement(f,p)),...Array.isArray(o)?o:[o]])});var B=(e,t)=>{let n=Wl.forwardRef(({className:r,...l},o)=>Wl.createElement(nf,{ref:o,iconNode:t,className:Bl(`lucide-${ef(e)}`,r),...l}));return n.displayName=`${e}`,n};var fr=B("ArrowUpRight",[["path",{d:"M7 7h10v10",key:"1tivn9"}],["path",{d:"M7 17 17 7",key:"1vkiza"}]]);var gt=B("CircleCheck",[["circle",{cx:"12",cy:"12",r:"10",key:"1mglay"}],["path",{d:"m9 12 2 2 4-4",key:"dzmm74"}]]);var dr=B("Copy",[["rect",{width:"14",height:"14",x:"8",y:"8",rx:"2",ry:"2",key:"17jyea"}],["path",{d:"M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2",key:"zix9uf"}]]);var pr=B("Eraser",[["path",{d:"m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21",key:"182aya"}],["path",{d:"M22 21H7",key:"t4ddhn"}],["path",{d:"m5 11 9 9",key:"1mo9qw"}]]);var mr=B("EyeOff",[["path",{d:"M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49",key:"ct8e1f"}],["path",{d:"M14.084 14.158a3 3 0 0 1-4.242-4.242",key:"151rxh"}],["path",{d:"M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143",key:"13bj9a"}],["path",{d:"m2 2 20 20",key:"1ooewy"}]]);var hr=B("Eye",[["path",{d:"M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0",key:"1nclc0"}],["circle",{cx:"12",cy:"12",r:"3",key:"1v7zrd"}]]);var vr=B("KeyRound",[["path",{d:"M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z",key:"1s6t7t"}],["circle",{cx:"16.5",cy:"7.5",r:".5",fill:"currentColor",key:"w0ekpg"}]]);var yr=B("LogIn",[["path",{d:"M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4",key:"u53s6r"}],["polyline",{points:"10 17 15 12 10 7",key:"1ail0h"}],["line",{x1:"15",x2:"3",y1:"12",y2:"12",key:"v6grx8"}]]);var mu=B("Server",[["rect",{width:"20",height:"8",x:"2",y:"2",rx:"2",ry:"2",key:"ngkwjq"}],["rect",{width:"20",height:"8",x:"2",y:"14",rx:"2",ry:"2",key:"iecqi9"}],["line",{x1:"6",x2:"6.01",y1:"6",y2:"6",key:"16zg32"}],["line",{x1:"6",x2:"6.01",y1:"18",y2:"18",key:"nzw8ys"}]]);var gr=B("ShieldAlert",[["path",{d:"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z",key:"oel41y"}],["path",{d:"M12 8v4",key:"1got3b"}],["path",{d:"M12 16h.01",key:"1drbdi"}]]);var kr=B("Timer",[["line",{x1:"10",x2:"14",y1:"2",y2:"2",key:"14vaq8"}],["line",{x1:"12",x2:"15",y1:"14",y2:"11",key:"17fdiu"}],["circle",{cx:"12",cy:"14",r:"8",key:"1e1u0o"}]]);var rf=Ve(kt(),1),Um=Symbol.for("react.element");var Am=Object.prototype.hasOwnProperty,$m=rf.__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED.ReactCurrentOwner,Vm={key:!0,ref:!0,__self:!0,__source:!0};function lf(e,t,n){var r,l={},o=null,i=null;n!==void 0&&(o=""+n),t.key!==void 0&&(o=""+t.key),t.ref!==void 0&&(i=t.ref);for(r in t)Am.call(t,r)&&!Vm.hasOwnProperty(r)&&(l[r]=t[r]);if(e&&e.defaultProps)for(r in t=e.defaultProps,t)l[r]===void 0&&(l[r]=t[r]);return{$$typeof:Um,type:e,key:o,ref:i,props:l,_owner:$m.current}}var w=lf,P=lf;var Ql="FA291532_U",Hm="https://trade.shoonya.com/OAuthlogin/investor-entry-level/login?api_key=FA291532_U&route_to=FA291532",of="https://api.shoonya.com/NorenWClientAPI/GenAcsTok";function Bm(e){let t=e.trim();if(!t)return"";try{let n=new URL(t);return n.searchParams.get("code")||n.searchParams.get("auth_code")||""}catch{let n=t.match(/[?&]code=([^&\s]+)/)||t.match(/code\s*[:=]\s*([A-Za-z0-9._-]+)/i);if(n)return decodeURIComponent(n[1]);if(/^[A-Za-z0-9._-]{4,}$/.test(t)&&!t.includes(" "))return t;return""}}function Wm({clientId:e,userId:t,secret:n,authCode:r,checksum:l}){return`import hashlib
from NorenRestApiPy.NorenApi import NorenApi

# Roz naya login karne par sirf AUTH_CODE badalta hai.
CLIENT_ID = "${e}"
USER_ID = "${t}"
SECRET_CODE = "${n}"
AUTH_CODE = "${r}"

# Checksum = SHA256(CLIENT_ID + SECRET_CODE + AUTH_CODE)
checksum = hashlib.sha256(
    (CLIENT_ID + SECRET_CODE + AUTH_CODE).encode()
).hexdigest()
# Is page par bana checksum: ${l||"—"}
# Token exchange endpoint: https://api.shoonya.com/NorenWClientAPI/GenAcsTok
# Request body: jData=<JSON payload>, Content-Type: text/plain

api = NorenApi(
    host="https://api.shoonya.com/NorenWClientAPI/",
    websocket="wss://api.shoonya.com/NorenWSAPI/",
)

result = api.login(
    userid=USER_ID,
    password=checksum,
    twoFA=AUTH_CODE,
    vendor_code=CLIENT_ID,
    api_secret=SECRET_CODE,
    imei="",
)

print(result)
# result me milega: access token / session token
# Token sirf 24 ghante valid hai. Refresh nahi hota — kal phir Step 1 se login karein.
`}function hu(){let[e,t]=ae.useState(Ql),[n,r]=ae.useState(""),[l,o]=ae.useState(""),[i,u]=ae.useState(""),[a,f]=ae.useState(""),[p,h]=ae.useState(!1),[m,g]=ae.useState(""),[k,S]=ae.useState(""),[O,c]=ae.useState(""),[s,d]=ae.useState(!1),v=ae.useRef(null),C=ae.useMemo(()=>{let U=e.trim()||Ql;if(U===Ql)return Hm;return`https://trade.shoonya.com/OAuthlogin/investor-entry-level/login?api_key=${encodeURIComponent(U)}&route_to=${encodeURIComponent(U)}`},[e]),E=()=>{let U=Bm(i);if(U)f(U),c("Auth code mil gaya. Ab neeche Secret Code daalkar code banayein.");else c("Isme code nahi mila. Redirect URL ka poora ?code=... wala hissa paste karein, ya code seedha daalein.")},N=async()=>{if(!e.trim()||!n.trim()||!l.trim()||!a.trim()){c("Client ID, User ID, Secret Code aur Auth Code — chaaron zaroori hain."),g(""),S("");return}try{let U=new TextEncoder().encode(e.trim()+l.trim()+a.trim()),sf=await crypto.subtle.digest("SHA-256",U),vu=Array.from(new Uint8Array(sf)).map((cf)=>cf.toString(16).padStart(2,"0")).join("");g(vu),S(Wm({clientId:e.trim(),userId:n.trim(),secret:l.trim(),authCode:a.trim(),checksum:vu})),c("Checksum ban gaya. Neeche Python code ready hai.")}catch{c("Checksum banane me dikkat aayi. Browser ko dobara load karke phir try karein.")}},_=()=>{if(!k||!v.current)return;v.current.select();try{document.execCommand("copy"),d(!0),c("Python code select ho gaya — ab apne editor me paste kar dein."),window.setTimeout(()=>d(!1),2500)}catch{c("Copy nahi hua. Code wale box me click karke khud select aur copy kar lein.")}},W=()=>{t(Ql),r(""),o(""),u(""),f(""),g(""),S(""),c("Saare field saaf kar diye gaye."),d(!1)},T="w-full rounded-xl border border-[var(--line)] bg-white px-3.5 py-3 text-[15px] text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[#d9480f22]",$e="mb-1.5 block text-[13px] font-semibold text-[var(--ink)]";return w("div",{"data-safe-area-inset-root":!0,style:{boxSizing:"border-box",paddingTop:"var(--safe-area-inset-top)",minHeight:"100vh",background:"var(--bg)"},className:"overflow-x-clip",children:P("div",{className:"mx-auto w-full max-w-[1120px] px-4 pb-14 pt-5 sm:px-6 sm:pt-7",children:[P("header",{className:"flex flex-wrap items-center justify-between gap-3",children:[w("p",{className:"text-[13px] font-bold uppercase tracking-[0.16em] text-[var(--accent)]",children:"Shoonya • Daily token helper"}),P("p",{className:"flex items-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold",children:[w(kr,{className:"h-3.5 w-3.5"})," Token 24 ghante valid • Refresh nahi hota"]})]}),P("main",{children:[P("div",{className:"mt-6 grid gap-6 lg:grid-cols-[1.05fr_0.95fr] lg:items-end",children:[P("div",{children:[w("h1",{className:"font-display text-[clamp(2.4rem,6vw,4.4rem)] font-semibold leading-[0.98] tracking-tight",children:"Aaj ka Access Token, bina uljhan ke banayein."}),w("p",{className:"mt-4 max-w-[620px] text-[16px] leading-7 text-[var(--muted)]",children:"Click karke login karein, redirect URL se code lein, aur yahin se checksum + Python code bana lein. Secret aur code sirf is browser me rehte hain — yeh page kuch save nahi karta."}),w("div",{className:"mt-5 flex flex-wrap gap-2",children:["1 · Login","2 · Code copy","3 · Paste","4 · Python code"].map((U)=>w("span",{className:"rounded-full bg-[var(--ink)] px-3 py-1.5 text-xs font-semibold text-white",children:U},U))})]}),P("section",{"aria-label":"Aaj ka shortcut",className:"rounded-[22px] bg-[var(--surface-2)] p-5 text-white shadow-lg sm:p-6",children:[P("p",{className:"flex items-center gap-2 text-sm font-bold",children:[w(vr,{className:"h-4 w-4 text-[var(--gold)]"})," Aaj ka shortcut"]}),w("p",{className:"mt-3 text-[15px] leading-6 text-white/80",children:"Client ID pehle se bhara hai. Login kholein, phir wapas aakar code paste karein."}),P("a",{href:C,target:"_blank",rel:"noopener",className:"mt-4 flex min-h-[48px] items-center justify-center gap-2 rounded-xl bg-[var(--accent)] px-4 py-3 text-[15px] font-bold text-white hover:bg-[#b93a0a]",children:["Shoonya Login खोलें ",w(fr,{className:"h-4 w-4"})]}),w("p",{className:"mt-3 break-all font-mono2 text-[11px] leading-5 text-white/55 [overflow-wrap:anywhere]",children:C})]})]}),P("div",{className:"mt-8 grid gap-5 lg:grid-cols-[1fr_1.15fr]",children:[P("div",{className:"space-y-5",children:[P("section",{className:"rounded-[20px] border border-[var(--line)] bg-[var(--surface)] p-5 sm:p-6",children:[P("div",{className:"flex items-start gap-3",children:[w("span",{className:"flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] font-display text-lg font-bold text-[var(--accent)]",children:"1"}),P("div",{children:[w("h2",{className:"text-xl font-bold",children:"Login karein"}),w("p",{className:"mt-1 text-sm leading-6 text-[var(--muted)]",children:"Upar wale button se Shoonya login kholein. Wahan User ID, Password aur Authenticator ka 6-digit TOTP daalein."})]})]}),P("label",{className:"mb-1.5 block text-[13px] font-semibold text-[var(--ink)] mt-5",htmlFor:"client",children:["Client ID ",w("span",{className:"font-normal text-[var(--muted)]",children:"(login link isi se banta hai)"})]}),w("input",{id:"client",className:"w-full rounded-xl border border-[var(--line)] bg-white px-3.5 py-3 text-[15px] text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[#d9480f22]",value:e,onChange:(U)=>t(U.target.value),placeholder:"FA291532_U",autoComplete:"off"}),w("p",{className:"mt-2 text-xs leading-5 text-[var(--muted)]",children:"Client ID badalenge to login link bhi turant badal jayega. Yeh ID Profile → API Key me milti hai."})]}),P("section",{className:"rounded-[20px] border border-[var(--line)] bg-[var(--surface)] p-5 sm:p-6",children:[P("div",{className:"flex items-start gap-3",children:[w("span",{className:"flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] font-display text-lg font-bold text-[var(--accent)]",children:"2"}),P("div",{children:[w("h2",{className:"text-xl font-bold",children:"Redirect URL se code lein"}),P("p",{className:"mt-1 text-sm leading-6 text-[var(--muted)]",children:["Login ke baad browser jahan pahunche, us poore URL ko copy karein. Usme ",w("span",{className:"font-mono2 font-semibold text-[var(--ink)]",children:"?code=XXXXXX"})," hoga — wahi Auth Code hai."]})]})]}),w("label",{className:"mb-1.5 block text-[13px] font-semibold text-[var(--ink)] mt-5",htmlFor:"redirect",children:"Redirect URL ya Auth Code paste karein"}),w("textarea",{id:"redirect",rows:3,className:"w-full rounded-xl border border-[var(--line)] bg-white px-3.5 py-3 text-[15px] text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[#d9480f22] font-mono2 text-sm",value:i,onChange:(U)=>u(U.target.value),placeholder:"https://aapki-redirect-url/?code=XXXXXX"}),P("div",{className:"mt-3 flex flex-wrap gap-2",children:[w("button",{type:"button",onClick:E,className:"rounded-xl bg-[var(--ink)] px-4 py-2.5 text-sm font-bold text-white",children:"Code nikaalein"}),w("button",{type:"button",onClick:()=>{u(""),f("")},className:"rounded-xl border border-[var(--line)] bg-white px-4 py-2.5 text-sm font-semibold",children:"Saaf karein"})]})]}),P("section",{className:"rounded-[20px] border border-[#f0b9a0] bg-[#fff3ec] p-5 sm:p-6",children:[P("h2",{className:"flex items-center gap-2 text-base font-bold",children:[w(gr,{className:"h-5 w-5 text-[var(--accent)]"})," Secret Code yahan nahi banta"]}),w("p",{className:"mt-2 text-sm leading-6 text-[#5b4238]",children:"Secret Code Shoonya ke Profile → API Key me pehle se bana hota hai. Yeh tool usko generate nahi karta — sirf aapke diye hue Secret + Auth Code se checksum banata hai. Secret ko screenshot ya chat me kabhi share na karein."})]})]}),P("section",{className:"h-fit rounded-[20px] border border-[var(--line)] bg-[var(--surface)] p-5 sm:p-6",children:[P("div",{className:"flex flex-wrap items-start justify-between gap-3",children:[P("div",{children:[w("span",{className:"flex h-9 w-9 items-center justify-center rounded-full bg-[var(--accent-soft)] font-display text-lg font-bold text-[var(--accent)]",children:"3"}),w("h2",{className:"mt-3 text-2xl font-bold",children:"Checksum + Python code banayein"}),P("p",{className:"mt-1 text-sm leading-6 text-[var(--muted)]",children:["Formula: ",w("span",{className:"font-mono2 font-semibold text-[var(--ink)]",children:"SHA256(Client ID + Secret Code + Auth Code)"})]})]}),P("button",{type:"button",onClick:W,className:"flex items-center gap-1.5 rounded-lg border border-[var(--line)] px-3 py-2 text-xs font-bold",children:[w(pr,{className:"h-3.5 w-3.5"})," Sab saaf karein"]})]}),P("div",{className:"mt-5 grid gap-4 sm:grid-cols-2",children:[P("div",{children:[w("label",{className:"mb-1.5 block text-[13px] font-semibold text-[var(--ink)]",htmlFor:"userid",children:"User ID"}),w("input",{id:"userid",className:"w-full rounded-xl border border-[var(--line)] bg-white px-3.5 py-3 text-[15px] text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[#d9480f22]",value:n,onChange:(U)=>r(U.target.value),placeholder:"Shoonya login ID",autoComplete:"off"})]}),P("div",{children:[w("label",{className:"mb-1.5 block text-[13px] font-semibold text-[var(--ink)]",htmlFor:"auth",children:"Auth Code"}),w("input",{id:"auth",className:"w-full rounded-xl border border-[var(--line)] bg-white px-3.5 py-3 text-[15px] text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[#d9480f22] font-mono2",value:a,onChange:(U)=>f(U.target.value),placeholder:"?code= wala code",autoComplete:"off"})]})]}),P("div",{className:"mt-4",children:[w("label",{className:"mb-1.5 block text-[13px] font-semibold text-[var(--ink)]",htmlFor:"secret",children:"Secret Code"}),P("div",{className:"relative",children:[w("input",{id:"secret",type:p?"text":"password",className:"w-full rounded-xl border border-[var(--line)] bg-white px-3.5 py-3 text-[15px] text-[var(--ink)] outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[#d9480f22] pr-12 font-mono2",value:l,onChange:(U)=>o(U.target.value),placeholder:"Profile → API Key se",autoComplete:"off"}),w("button",{type:"button",onClick:()=>h(!p),"aria-label":p?"Secret chhupayein":"Secret dikhayein",className:"absolute right-2 top-1/2 -translate-y-1/2 rounded-lg p-2 text-[var(--muted)] hover:text-[var(--ink)]",children:p?w(mr,{className:"h-4 w-4"}):w(hr,{className:"h-4 w-4"})})]})]}),P("button",{type:"button",onClick:N,className:"mt-5 flex min-h-[50px] w-full items-center justify-center gap-2 rounded-xl bg-[var(--accent)] px-4 py-3 text-[15px] font-bold text-white hover:bg-[#b93a0a]",children:[w(yr,{className:"h-4 w-4"})," Checksum + Python Code बनाएं"]}),O&&w("p",{role:"status",className:"mt-3 rounded-xl bg-[var(--mint)] px-3 py-2.5 text-sm font-medium leading-6",children:O}),m&&P("div",{className:"mt-5 rounded-xl border border-[var(--line)] bg-[#faf7ee] p-4",children:[w("p",{className:"text-xs font-bold uppercase tracking-wider text-[var(--muted)]",children:"Aapka checksum"}),w("p",{className:"mt-2 break-all font-mono2 text-[13px] leading-6 [overflow-wrap:anywhere]",children:m})]}),k&&P("div",{className:"mt-4",children:[P("div",{className:"mb-2 flex items-center justify-between",children:[w("p",{className:"text-sm font-bold",children:"Python template — copy karke chalayein"}),P("button",{type:"button",onClick:_,className:"flex items-center gap-1.5 rounded-lg bg-[var(--ink)] px-3 py-2 text-xs font-bold text-white",children:[s?w(gt,{className:"h-3.5 w-3.5"}):w(dr,{className:"h-3.5 w-3.5"})," ",s?"Select ho gaya":"Code copy karein"]})]}),w("textarea",{ref:v,readOnly:!0,value:k,rows:16,className:"w-full rounded-xl border border-[var(--line)] bg-[#141814] p-4 font-mono2 text-[12.5px] leading-6 text-[#e8e6dd] outline-none","aria-label":"Bana hua Python code"}),P("p",{className:"mt-2 text-xs leading-5 text-[var(--muted)]",children:["Is code ko apne computer par chalayein. Token milne ke baad is page ke field ",w("button",{type:"button",onClick:W,className:"font-bold underline",children:"saaf"})," kar dein."]})]})]})]}),P("section",{className:"mt-6 rounded-[20px] border border-[var(--line)] bg-white p-5 sm:p-6",children:[w("h2",{className:"text-lg font-bold",children:"Token exchange endpoint"}),P("p",{className:"mt-2 text-sm leading-6 text-[var(--muted)]",children:["Auth Code se access token lene ke liye yahi endpoint use hota hai. Body me ",w("span",{className:"font-mono2 font-semibold text-[var(--ink)]",children:"jData=<JSON payload>"})," bhejte hain, Content-Type ",w("span",{className:"font-mono2 font-semibold text-[var(--ink)]",children:"text/plain"})," hota hai."]}),w("a",{href:of,target:"_blank",rel:"noopener",className:"mt-3 inline-block break-all font-mono2 text-sm font-semibold text-[var(--accent)] underline [overflow-wrap:anywhere]",children:of})]}),P("section",{className:"mt-6 rounded-[20px] border border-[var(--line)] bg-white p-5 sm:p-6",children:[w("h2",{className:"text-lg font-bold",children:"Kal phir? Wahi 2 minute ka pipe"}),P("ol",{className:"mt-3 grid gap-3 text-sm leading-6 text-[var(--muted)] sm:grid-cols-4",children:[P("li",{children:[w("strong",{className:"text-[var(--ink)]",children:"1. Login"}),w("br",{}),"Upar ke button se login karein."]}),P("li",{children:[w("strong",{className:"text-[var(--ink)]",children:"2. Code"}),w("br",{}),"Redirect URL se naya code lein."]}),P("li",{children:[w("strong",{className:"text-[var(--ink)]",children:"3. Paste"}),w("br",{}),"Yahan code + Secret daalein."]}),P("li",{children:[w("strong",{className:"text-[var(--ink)]",children:"4. Run"}),w("br",{}),"Python code chalakar token lein."]})]})]})]}),w("footer",{className:"mt-6 text-xs leading-5 text-[var(--muted)]",children:"Yeh helper Shoonya se juda hua nahi hai aur aapka Secret, Auth Code ya token server par nahi bhejta. Sab kuch sirf is browser tab me hota hai."})]})})}af.createRoot(document.getElementById("root")).render(w(uf.default.StrictMode,{children:w(hu,{})}));
</script>
  <script data-metaai-external-links="1">(function(){function m(a){var h=a.getAttribute("href");if(!h)return;try{var u=new URL(h,document.baseURI);if(((u.protocol==="http:"||u.protocol==="https:")&&u.host!==location.host)||u.protocol==="mailto:"||u.protocol==="tel:"||u.protocol==="sms:"){a.target="_blank";a.rel="noopener noreferrer";}}catch(e){}}function s(){document.querySelectorAll("a[href]").forEach(m);}if(document.readyState!=="loading"){s();}else{document.addEventListener("DOMContentLoaded",s);}document.addEventListener("click",function(e){var a=e.target&&e.target.closest&&e.target.closest("a[href]");if(a){m(a);}},true);})();</script>
  <script type="application/json" data-clippy-inline-media-manifest="1">{"version":1,"slots":[]}</script>
</body>
</html>
