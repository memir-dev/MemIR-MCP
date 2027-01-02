import { GET } from '@/app/api/health/route';

export async function testHealthEndpoint() {
  return GET();
}
