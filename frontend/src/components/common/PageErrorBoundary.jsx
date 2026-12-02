import React from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, RotateCcw, ArrowLeft } from 'lucide-react'

/**
 * Page-level error boundary that isolates routed page rendering failures
 * from the persistent AppShell navigation and authentication state.
 */
export default class PageErrorBoundary extends React.Component {
  constructor(props) {
    super(props)
    this.state = { hasError: false, error: null }
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error }
  }

  componentDidCatch(error, errorInfo) {
    if (import.meta.env?.DEV) {
      console.error('PageErrorBoundary caught rendering error:', error, errorInfo)
    }
  }

  componentDidUpdate(prevProps) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, error: null })
    }
  }

  handleReset = () => {
    this.setState({ hasError: false, error: null })
    this.props.onReset?.()
  }

  render() {
    if (!this.state.hasError) {
      return this.props.children
    }

    const {
      fallbackTitle = 'Something went wrong while rendering this page',
      fallbackDescription = 'The navigation sidebar and your active session remain intact. You can retry loading this view or return to the dashboard.',
    } = this.props

    const safeDetail =
      import.meta.env?.DEV && this.state.error?.message
        ? String(this.state.error.message)
        : null

    return (
      <div
        role="alert"
        className="max-w-2xl mx-auto my-12 rounded-2xl border border-rose-200 glass-panel-strong p-8 shadow-sm space-y-5"
      >
        <div className="flex items-start gap-4">
          <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-rose-100 text-rose-700 border border-rose-200">
            <AlertTriangle className="h-6 w-6" />
          </div>
          <div className="space-y-1.5 min-w-0">
            <h2 className="text-lg font-bold text-stone-900 tracking-tight">
              {fallbackTitle}
            </h2>
            <p className="text-sm text-stone-600 leading-relaxed">
              {fallbackDescription}
            </p>
            {safeDetail && (
              <p className="text-xs font-mono text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-3 py-2 break-words">
                {safeDetail}
              </p>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3 pt-2 border-t border-stone-200">
          <button
            type="button"
            onClick={this.handleReset}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white text-xs font-mono font-semibold uppercase tracking-wider transition-colors"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            <span>Retry</span>
          </button>

          <Link
            to="/dashboard"
            onClick={this.handleReset}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg border border-stone-200 glass-control hover:bg-stone-50 text-stone-700 text-xs font-mono font-semibold uppercase tracking-wider transition-colors"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Back to Dashboard</span>
          </Link>
        </div>
      </div>
    )
  }
}
