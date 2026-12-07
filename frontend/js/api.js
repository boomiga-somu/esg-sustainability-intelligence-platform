(() => {
  const api = async (path, options = {}) => {
    const response = await fetch(`/api${path}`, options);
    if (!response.ok) {
      let message = response.statusText;
      try { message = (await response.json()).detail || message; } catch {}
      throw new Error(message);
    }
    return response.json();
  };

  const post = (path, body) => api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });

  window.ESGApi = Object.freeze({ api, post });
})();