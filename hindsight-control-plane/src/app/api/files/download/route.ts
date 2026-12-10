import { NextRequest, NextResponse } from "next/server";
import { localizeApiErrorPayload } from "@/lib/i18n/api-errors";
import { dataplaneFileDownloadUrl, getDataplaneHeaders } from "@/lib/hindsight-client";

/**
 * Download a stored file (e.g. an async document-export archive) by its storage
 * key, from an operation's result_metadata.storage_key. We proxy it through the
 * dataplane with server-side auth and stream the bytes back so the browser
 * downloads it directly, whatever file storage backend the dataplane uses.
 */
export async function GET(request: NextRequest) {
  try {
    const key = request.nextUrl.searchParams.get("key") ?? "";
    // Only ever the file-download endpoint — never an arbitrary dataplane path (SSRF guard).
    const url = dataplaneFileDownloadUrl(key);
    if (!url) {
      return NextResponse.json(
        localizeApiErrorPayload(request, {
          error: "A valid file storage key is required",
          errorKey: "api.errors.validation.missingRequestData",
        }),
        { status: 400 }
      );
    }

    const response = await fetch(url, { headers: getDataplaneHeaders() });
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      return NextResponse.json(error, { status: response.status });
    }

    const fallbackName = key.split("/").pop() || "download.zip";
    // Always a download, never rendered: this route answers from the UI's own
    // origin, and a stored file's type is whatever it was stored with. The
    // dataplane's filename is kept; an "inline" disposition from it is not.
    const disposition = response.headers
      .get("content-disposition")
      ?.replace(/^\s*inline\b/i, "attachment");
    return new NextResponse(response.body, {
      status: 200,
      headers: {
        "Content-Type": response.headers.get("content-type") || "application/zip",
        "Content-Disposition": disposition?.startsWith("attachment")
          ? disposition
          : `attachment; filename="${fallbackName}"`,
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch (error) {
    console.error("Error downloading file:", error);
    return NextResponse.json(
      localizeApiErrorPayload(request, {
        error: "Failed to download file",
        errorKey: "api.errors.documents.export",
      }),
      { status: 500 }
    );
  }
}
