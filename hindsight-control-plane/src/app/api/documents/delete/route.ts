import { NextRequest, NextResponse } from "next/server";
import { localizeApiErrorPayload, missingQueryParam } from "@/lib/i18n/api-errors";
import { dataplaneBankUrl, getDataplaneHeaders } from "@/lib/hindsight-client";

// Bulk document delete: the body (document_ids / id_prefix / tags / tags_match / metadata /
// dry_run) is forwarded unchanged, so a new selector field needs no change here.
export async function POST(request: NextRequest) {
  try {
    const bankId = request.nextUrl.searchParams.get("bank_id");
    if (!bankId) return missingQueryParam(request, "bank_id");

    const body = await request.json();
    const response = await fetch(dataplaneBankUrl(bankId, "/documents/delete"), {
      method: "POST",
      headers: getDataplaneHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body),
    });

    const data = await response.json().catch(() => ({ detail: response.statusText }));
    return NextResponse.json(data, { status: response.status });
  } catch (error) {
    console.error("Error deleting documents:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to delete documents",
        errorKey: "api.errors.documents.delete",
      }),
      { status: 500 }
    );
  }
}
