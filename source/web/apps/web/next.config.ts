import type { NextConfig } from 'next';

const config: NextConfig = {
  distDir: process.env.NEXT_DIST_DIR || '.next',
  poweredByHeader: false,
  experimental: { middlewareClientMaxBodySize: '44mb', proxyTimeout: 540000 },
  async headers() {
    return [{
      source: '/:path*',
      headers: [
        { key: 'Content-Security-Policy', value: "frame-ancestors 'none'" },
        { key: 'X-Frame-Options', value: 'DENY' },
        { key: 'X-Content-Type-Options', value: 'nosniff' },
        { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
      ],
    }];
  },
  async rewrites() {
    const backend = process.env.API_BASE_URL || 'http://127.0.0.1:8000';
    return [
      { source: '/api/:path*', destination: backend + '/api/:path*' },
      { source: '/openapi.json', destination: backend + '/openapi.json' },
    ];
  },
};
export default config;
