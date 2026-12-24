/**
 * The mutation scope of every write that can replace a property's lists on one
 * branch. TanStack Query runs the mutations of a scope one after another, so a
 * Save pressed while an Accept is still running waits for its result.
 */
export const propertyWriteScope = (slug: string, branchId: string | null) => ({
  id: `property-lists:${slug}:${branchId ?? 'main'}`,
})
