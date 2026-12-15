import { proxySessionRequest } from "@/lib/sessions-proxy";

type Params = { params: Promise<{ bankId: string }> };

export async function GET(request: Request, { params }: Params) {
  const { bankId } = await params;
  return proxySessionRequest(request, bankId, "/sessions/search", "GET", "search");
}
