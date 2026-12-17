// API functions for Toolset Manager
import { refreshInitData } from './init-data.js';
import { fetchWithTimeout } from './fetch.js';
import { responseError } from './fetch.js';

// An OAuth callback can register tools in another tab after /api/init.
// Read the current registry each time the editor opens.
export async function getToolsets() {
  const data = await fetchWithTimeout('/api/toolsets');
  return data.toolsets || [];
}

export async function getCurrentToolset() {
  return fetchWithTimeout('/api/toolsets/current');
}

export async function getFunctions() {
  return fetchWithTimeout('/api/functions?include_offline=1');
}

export async function activateToolset(name) {
  const res = await fetch(`/api/toolsets/${encodeURIComponent(name)}/activate`, {
    method: 'POST'
  });
  if (!res.ok) throw await responseError(res);
  return await res.json();
}

export async function saveCustomToolset(name, functionList, expected) {
  const res = await fetch('/api/toolsets/custom', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, functions: functionList, expected_functions: expected })
  });
  if (!res.ok) throw await responseError(res);
  const data = await res.json();
  refreshInitData();  // bust cached toolset list so persona/chat dropdowns see the change
  return data;
}

export async function deleteToolset(name) {
  const res = await fetch(`/api/toolsets/${encodeURIComponent(name)}`, {
    method: 'DELETE'
  });
  if (!res.ok) throw await responseError(res);
  const data = await res.json();
  refreshInitData();  // bust cached toolset list so persona/chat dropdowns see the deletion
  return data;
}

export async function setToolsetEmoji(name, emoji) {
  const res = await fetch(`/api/toolsets/${encodeURIComponent(name)}/emoji`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ emoji })
  });
  if (!res.ok) throw await responseError(res);
  const data = await res.json();
  refreshInitData();  // bust cached toolset list so the emoji updates in dropdowns
  return data;
}
