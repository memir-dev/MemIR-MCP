export function createSseResponse(channel: string): Response {
  return new Response(`stream:${channel}`);
}
