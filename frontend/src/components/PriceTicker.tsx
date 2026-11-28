"use client";

import { useState, useEffect, useRef } from 'react';

export function PriceTicker({ symbol = 'BTCUSDT' }: { symbol?: string }) {
  const [price, setPrice] = useState<number | null>(null);
  const [flash, setFlash] = useState<'up' | 'down' | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const priceRef = useRef<number | null>(null);
  const flashTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const url = `wss://stream.binance.com:9443/ws/${symbol.toLowerCase()}@ticker`;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let cancelled = false;

    const connect = () => {
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onmessage = (event) => {
        let data: { c?: string };
        try {
          data = JSON.parse(event.data);
        } catch {
          return;
        }
        if (!data.c) return;

        const currentPrice = parseFloat(data.c);
        if (!Number.isFinite(currentPrice)) return;

        const previous = priceRef.current;
        priceRef.current = currentPrice;
        setPrice(currentPrice);

        if (previous !== null && previous !== currentPrice) {
          setFlash(currentPrice > previous ? 'up' : 'down');
          if (flashTimerRef.current) clearTimeout(flashTimerRef.current);
          flashTimerRef.current = setTimeout(() => setFlash(null), 500);
        }
      };

      ws.onclose = () => {
        if (!cancelled) reconnectTimer = setTimeout(connect, 3000);
      };

      ws.onerror = () => {
        ws.close();
      };
    };

    connect();
    return () => {
      cancelled = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (flashTimerRef.current) {
        clearTimeout(flashTimerRef.current);
        flashTimerRef.current = null;
      }
      if (wsRef.current) {
        wsRef.current.onclose = null; // Prevent reconnect loop on unmount
        wsRef.current.close();
      }
    };
  }, [symbol]);

  if (price === null) return (
    <div className="px-3 py-1.5 rounded-lg border bg-[rgba(255,255,255,0.02)] border-[rgba(255,255,255,0.08)] flex items-center gap-2">
      <span className="text-xs text-[#a1a1aa] font-medium animate-pulse">Loading...</span>
    </div>
  );

  return (
    <div className={`px-3 py-1.5 rounded-lg border transition-colors duration-300 flex items-center gap-2 ${
      flash === 'up' 
        ? 'bg-[rgba(34,197,94,0.1)] border-[rgba(34,197,94,0.4)]' 
        : flash === 'down' 
          ? 'bg-[rgba(239,68,68,0.1)] border-[rgba(239,68,68,0.4)]' 
          : 'bg-[rgba(255,255,255,0.02)] border-[rgba(255,255,255,0.08)]'
    }`}>
      <span className="text-xs text-[#a1a1aa] font-medium">{symbol.replace('USDT', '-USD')}</span>
      <div className={`text-sm font-mono font-bold ${
        flash === 'up' 
          ? 'text-[#22c55e]' 
          : flash === 'down' 
            ? 'text-[#ef4444]' 
            : 'text-white'
      }`}>
        ${price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
      </div>
    </div>
  );
}
