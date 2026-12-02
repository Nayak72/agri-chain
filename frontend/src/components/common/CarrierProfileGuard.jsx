import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { transportersApi } from '../../api/commerce.api'
import { useAuth } from '../../context/AuthContext'
import { normalizeRole, ROLES } from '../../constants/roles'

export default function CarrierProfileGuard({ approved = false, children }) {
  const { user } = useAuth()
  const carrier = normalizeRole(user?.role) === ROLES.TRANSPORTER
  const profile = useQuery({
    queryKey: ['transporters', user?.id, 'self'],
    queryFn: () => transportersApi.list().then(response => response.data[0] || null),
    enabled: carrier,
  })
  if (!carrier) return children
  if (profile.isPending) return <p>Checking company profile…</p>
  if (profile.isError) return <p role="alert">Unable to load your company profile. <button onClick={profile.refetch}>Retry</button></p>
  if (!profile.data) return <p><Link to="/transporters">Onboard your company in the Transporter Directory</Link> to continue.</p>
  if (approved && (profile.data.approval_status !== 'APPROVED' || !profile.data.is_active)) {
    return <p>Your company must be active and approved by an administrator to quote or create shipments.</p>
  }
  return children
}
