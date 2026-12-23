import { ApiError } from "@/lib/api-client";

export function isSourcePolicyConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409 && error.code === "source_policy_changed";
}
