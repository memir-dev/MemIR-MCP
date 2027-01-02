import { GET } from '@/app/api/stream/route';

export async function testStreamEndpoint() {
  return GET();
}
