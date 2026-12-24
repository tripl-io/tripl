/**
 * The `behavior` for a scroll started from script. An explicit "smooth" is not
 * overridden by CSS, so the reduced-motion preference has to be read here.
 */
export function scrollBehavior(): ScrollBehavior {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"
}
