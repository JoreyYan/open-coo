// 本公司配置(私有,不随开源导出;公开版里是一份全空的)。后端地址:环境变量优先,其次这里
const site = require('./site_config.json')

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  async rewrites() {
    const backendUrl = process.env.NEXT_PUBLIC_API_URL || site.API_BASE_URL;
    return [
      {
        source: '/api/:path*',
        destination: `${backendUrl}/api/:path*`,
      },
    ]
  },
  webpack: (config, { isServer }) => {
    // Suppress @react-three/fiber semver warnings with React 19
    config.ignoreWarnings = [
      { module: /node_modules\/@react-three\/fiber/ },
    ]
    return config
  },
}

module.exports = nextConfig
