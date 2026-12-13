export async function getJson(url) {
  const response = await fetch(url, {
    method: 'GET',
    credentials: 'same-origin',
    headers: { 'Accept': 'application/json' },
    cache: 'no-store',
  });
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}
export const endpoints = Object.freeze({
  health: '/api/v1/health',
  evidence: (page, filters) => '/api/v1/bootstrap/evidence/' + encodeURIComponent(page) + '?' + new URLSearchParams(filters).toString(),
  topology: '/api/v1/bootstrap/topology',
  modules: '/api/v1/bootstrap/modules',
  docs: '/api/v1/bootstrap/docs',
  doc: id => '/api/v1/bootstrap/docs/' + id.split('/').map(encodeURIComponent).join('/'),
});
