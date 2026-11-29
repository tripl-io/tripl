import { api } from './client'
import type { ProjectMember, ProjectMemberRole } from '../types'

/**
 * Project membership. Anyone who can see the project may list its members;
 * adding, re-roling and removing are for the organization's owners and admins
 * and the project's creator, and the server enforces that.
 */
export const projectMembersApi = {
  list: (slug: string, signal?: AbortSignal) =>
    api.get<ProjectMember[]>(`/projects/${slug}/members`, signal),
  /**
   * `subscribeEventTypeIds` subscribes the new member to those event types of
   * the project in the same request, as if they had pressed Watch on each.
   */
  add: (slug: string, userId: string, role: ProjectMemberRole, subscribeEventTypeIds: string[] = []) =>
    api.post<ProjectMember>(`/projects/${slug}/members`, {
      user_id: userId,
      role,
      ...(subscribeEventTypeIds.length > 0 ? { subscribe_event_type_ids: subscribeEventTypeIds } : {}),
    }),
  updateRole: (slug: string, userId: string, role: ProjectMemberRole) =>
    api.patch<ProjectMember>(`/projects/${slug}/members/${userId}`, { role }),
  remove: (slug: string, userId: string) => api.del(`/projects/${slug}/members/${userId}`),
}
