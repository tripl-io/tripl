import { Link } from 'react-router-dom'
import { X } from 'lucide-react'
import { toast } from 'sonner'
import { useAuth } from '@/components/auth-context'
import { Panel } from '@/components/settings/kit'
import { FIRST_WORDS } from '@/lib/firstWords'
import { setFirstWordsDismissed, useFirstWordsDismissed } from '@/lib/firstWordsDismissal'
import { termAnchor } from '@/lib/glossary'
import { currentOrgSlug, projectPath } from '@/lib/navigation'

/**
 * The Concepts page's "Start with six words", on Home the first time a person
 * opens it. Concepts is the right place for the glossary but people find it
 * last; the words (source, incident, alert...) are what every number on Home is
 * written in. Each word links to its row there. Closed per person, with Undo.
 */
export function FirstWordsCard({ slug }: { slug: string }) {
  const { user } = useAuth()
  const dismissed = useFirstWordsDismissed(user?.id)
  if (!user || dismissed) return null
  const userId = user.id

  function handleDismiss(): void {
    setFirstWordsDismissed(userId, true)
    toast('Six words hidden', {
      id: `first-words-dismissed:${userId}`,
      description: 'They stay on the Concepts page.',
      action: { label: 'Undo', onClick: () => setFirstWordsDismissed(userId, false) },
    })
  }

  const concepts = projectPath(currentOrgSlug(), slug, '/concepts')
  return (
    <Panel
      title="Start with six words"
      subtitle="What the numbers on this page are written in."
      right={
        <button
          type="button"
          onClick={handleDismiss}
          aria-label="Hide the six words"
          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-sm text-fg-tertiary transition-colors hover:bg-[var(--surface-hover)]"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      }
    >
      <ul className="m-0 grid list-none grid-cols-1 gap-x-6 gap-y-2 p-4 sm:grid-cols-2">
        {FIRST_WORDS.map((word) => (
          <li key={word.term} className="text-body-sm">
            <Link
              to={`${concepts}#${termAnchor(word.term)}`}
              className="font-medium text-accent no-underline hover:underline"
            >
              {word.term}
            </Link>
            <span className="text-fg-tertiary"> — {word.definition.split(/(?<=\.)\s/)[0]}</span>
          </li>
        ))}
      </ul>
      <div className="border-t border-border-subtle px-4 py-2 text-caption">
        <Link to={concepts} className="text-accent no-underline hover:underline">
          Read all concepts
        </Link>
      </div>
    </Panel>
  )
}
