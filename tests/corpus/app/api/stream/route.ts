import { createSseResponse } from '@/lib/sse';

export async function GET(): Promise<Response> {
  return createSseResponse('events');
}
