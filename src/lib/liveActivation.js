// Hook-free bridge so AuthProvider can re-enable the live cache after a
// successful login without depending on provider nesting order.
let reactivator = null

export function setLiveReactivator(fn) {
  reactivator = fn
}

export function reactivateLive() {
  if (reactivator) reactivator()
}
