import React from 'react'
import { cn } from '@/lib/utils'

/**
 * Standardized accessible form field wrapper linking label, hint, and alert error.
 */
export function FormField({
  id,
  label,
  required = false,
  hint,
  error,
  className,
  labelClassName,
  children,
}) {
  const hintId = hint ? `${id}-hint` : undefined
  const errorId = error ? `${id}-error` : undefined
  const describedBy = [hintId, errorId].filter(Boolean).join(' ') || undefined

  return (
    <div className={cn('space-y-1.5', className)}>
      {label && (
        <label
          htmlFor={id}
          className={cn(
            'block text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider',
            labelClassName,
          )}
        >
          {label}
          {required ? ' *' : ''}
        </label>
      )}
      {typeof children === 'function' ? children({ id, describedBy, invalid: Boolean(error) }) : children}
      {hint && (
        <p id={hintId} className="text-[11px] font-mono text-[#7A887E]">
          {hint}
        </p>
      )}
      {error && (
        <p id={errorId} role="alert" className="text-xs font-mono text-red-700">
          {error}
        </p>
      )}
    </div>
  )
}

export default FormField
