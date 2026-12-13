/** CHG-577 LDAPPAGE577-001: one page of the LDAP group table, filtered by group name or path. */
export const LDAP_GROUP_PAGE_SIZE = 50;

type GroupLike = { group_name: string; path: string | null };

export function ldapGroupListPage<T extends GroupLike>(groups: T[], query: string, page: number, pageSize = LDAP_GROUP_PAGE_SIZE) {
  const term = query.trim().toLocaleLowerCase();
  const matching = term ? groups.filter(group => group.group_name.toLocaleLowerCase().includes(term) || (group.path ?? "").toLocaleLowerCase().includes(term)) : groups;
  const pageCount = Math.max(1, Math.ceil(matching.length / pageSize));
  const current = Math.min(Math.max(1, page), pageCount);
  return { rows: matching.slice((current - 1) * pageSize, current * pageSize), matching: matching.length, page: current, pageCount };
}
