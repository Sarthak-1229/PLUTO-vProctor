import React from 'react'

export function MarketSource({ source, statistics = false }) {
  if (source !== 'adzuna') return source
  return (
    <a href="https://www.adzuna.in" target="_blank" rel="noopener noreferrer"
      className="inline-flex items-center justify-center underline font-bold normal-case"
      style={statistics ? undefined : { minWidth: 116, minHeight: 23, fontSize: 18 }}>
      {statistics ? 'The Adzuna API' : 'Adzuna'}
    </a>
  )
}
