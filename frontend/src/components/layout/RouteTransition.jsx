import { useLocation, useOutlet } from 'react-router-dom'

// Keep routed content mounted across query-only updates; animate pathname changes via CSS.
export default function RouteTransition() {
  const { pathname } = useLocation()
  const outlet = useOutlet()

  return (
    <div className="route-content">
      <div key={pathname} className="route-enter">
        {outlet}
      </div>
    </div>
  )
}
