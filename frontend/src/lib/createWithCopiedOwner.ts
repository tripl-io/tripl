import { ApiError } from '@/api/client'

const OWNER_NOT_A_MEMBER = 'Owner must be a member of this project'

/**
 * Creates a copy that keeps its source's owner. Only the server knows everyone
 * who may own it (a group grant shows in no list the app reads), so the owner
 * is sent first and left out only when the server refuses them.
 */
export async function createWithCopiedOwner<P extends { owner_id?: string | null }, T>(
  create: (payload: P) => Promise<T>,
  payload: P,
  copiedOwnerId: string | null | undefined,
): Promise<{ created: T; ownerDropped: boolean }> {
  try {
    return { created: await create(payload), ownerDropped: false }
  } catch (error) {
    const refused =
      !!copiedOwnerId &&
      payload.owner_id === copiedOwnerId &&
      error instanceof ApiError &&
      error.status === 422 &&
      error.message === OWNER_NOT_A_MEMBER
    if (!refused) throw error
    return { created: await create({ ...payload, owner_id: null }), ownerDropped: true }
  }
}
