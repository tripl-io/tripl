import { useContext } from 'react'
import { BranchContext, type BranchContextValue } from '@/components/branch-context-internal'

export function useBranchContext(): BranchContextValue {
  const ctx = useContext(BranchContext)
  if (!ctx) {
    // Safe default for pages mounted outside a BranchProvider (auth/root): act as main.
    return { branchId: null, setBranchId: () => {}, slug: null }
  }
  return ctx
}

/** Shorthand for callers that only need the branch id. */
export function useActiveBranchId(): string | null {
  return useBranchContext().branchId
}

export interface BranchLinkProps {
  to: string
  /** Read by BranchProvider once the navigation commits. */
  state?: { switchBranch: null }
}

function branchLinkProps(path: string, branchId: string | null): BranchLinkProps {
  return branchId
    ? { to: `${path}${path.includes('?') ? '&' : '?'}branch=${encodeURIComponent(branchId)}` }
    : { to: path, state: { switchBranch: null } }
}

/** Props for a link that opens a page in a given branch (null = main).
 *
 * The `?branch=` in the URL is what makes the link shareable, and the provider
 * follows it on navigation. A link to MAIN carries no param, and an address
 * without one keeps the current selection, so it says so in the navigation
 * state instead. Nothing happens on click: the branch changes only when the
 * navigation commits, so an unsaved-changes guard can still stop it, and a
 * Cmd/Ctrl+click leaves this tab's branch alone. Pass `state` along with `to`.
 */
export function useBranchLinkProps(): (path: string, branchId: string | null) => BranchLinkProps {
  return branchLinkProps
}
