import { Fragment, type ReactNode } from 'react'

/**
 * A name with a line-break opportunity after each separator, so a long
 * identifier wraps at `_`, `:`, `/`, `.` or `,` instead of mid-word at a narrow width
 * ("forecast_par / ameters").
 */
export function breakable(name: string): ReactNode {
  const parts = name.split(/(?<=[_:/.,])/)
  return parts.map((part, index) => (
    <Fragment key={index}>
      {index > 0 && <wbr />}
      {part}
    </Fragment>
  ))
}
