function createResponseCache() {
  function sendCachedJson(res, payload) {
    return res.json(payload);
  }
  return { sendCachedJson };
}

function handleRequest(res) {
  const cache = createResponseCache();
  return cache.sendCachedJson(res, { ok: true });
}

module.exports = { createResponseCache, handleRequest };
