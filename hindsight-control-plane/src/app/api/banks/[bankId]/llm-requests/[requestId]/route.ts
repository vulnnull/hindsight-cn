import { sdk, lowLevelClient } from "@/lib/hindsight-client";
import { respondWithSdk } from "@/lib/sdk-response";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ bankId: string; requestId: string }> }
) {
  const { bankId, requestId } = await params;
  const response = await sdk.getLlmRequest({
    client: lowLevelClient,
    path: { bank_id: bankId, request_id: requestId },
  });
  return respondWithSdk(response, "Failed to get LLM request", {
    request,
    errorKey: "api.errors.llmRequests.get",
  });
}
