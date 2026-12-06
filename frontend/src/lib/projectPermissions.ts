import type { ProjectMemberCandidate, ProjectMemberResponse } from "@/lib/api";


export type { ProjectMemberCandidate } from "@/lib/api";
export type ProjectMemberRole = "owner" | "editor" | "viewer";
type ProjectMemberOwnerProtection = "last_owner" | "self_owner";


export function projectMemberOwnerProtection(
  member: ProjectMemberResponse,
  members: ProjectMemberResponse[],
  currentUserId: string | null | undefined,
): ProjectMemberOwnerProtection | null {
  if (!member.roles.includes("owner")) return null;
  const ownerCount = members.filter((row) => row.roles.includes("owner")).length;
  if (ownerCount <= 1) return "last_owner";
  if (currentUserId && member.user_id === currentUserId) return "self_owner";
  return null;
}


export function availableProjectMemberCandidates(
  candidates: ProjectMemberCandidate[],
  members: ProjectMemberResponse[],
  pendingUserIds: ReadonlySet<string>,
): ProjectMemberCandidate[] {
  return candidates.filter((candidate) => {
    if (!candidate.is_active || pendingUserIds.has(candidate.id)) return false;
    return !members.some((member) => member.user_id === candidate.id);
  });
}

/**
 * CHG-538 UIFIX538-004: the result of adding several members one by one. `outcomes` holds, per tried user, null for an
 * added (or already present) member and the error for a refused one. Added users leave the pending list; refused and
 * untried users stay, so a retry sends only them.
 */
export function settleProjectMemberBatch<T extends { id: string }>(pending: readonly T[], outcomes: ReadonlyMap<string, unknown>) {
  const succeeded = (user: T) => outcomes.has(user.id) && outcomes.get(user.id) === null;
  const failures = new Map<string, unknown>();
  for (const user of pending) if (outcomes.has(user.id) && outcomes.get(user.id) !== null) failures.set(user.id, outcomes.get(user.id));
  return { added: pending.filter(succeeded), remaining: pending.filter((user) => !succeeded(user)), failures };
}
