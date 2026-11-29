import { demoStart, demoStatus } from "@/lib/demo";

export const dynamic = "force-dynamic";

export async function GET(req: Request): Promise<Response> {
  return demoStatus(req);
}

export async function POST(req: Request): Promise<Response> {
  return demoStart(req);
}
