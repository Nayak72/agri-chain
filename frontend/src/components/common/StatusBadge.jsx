import React from 'react'
import { Badge } from '@/components/ui/badge'
import { formatStatus } from '@/utils'
import { resolveStatusVariant } from '@/constants/status'

export function StatusBadge({ status, context = 'common', className }) {
  if (!status) return <span className="text-stone-400 font-mono text-xs">—</span>

  const variant = resolveStatusVariant(status, context)

  return (
    <Badge variant={variant} className={className}>
      {formatStatus(status)}
    </Badge>
  )
}

export default StatusBadge
