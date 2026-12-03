export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: { extend: {
    fontFamily: { sans: ['Inter', 'ui-sans-serif', 'system-ui', 'sans-serif'] },
    colors: { ink: '#0f1222', muted: '#6b7085', line: '#e9eaf0', canvas: '#f7f8fb', brand: { 50: '#f0f0ff', 100: '#e3e3fd', 500: '#5b5bd6', 600: '#4a49c4', 700: '#3d3ca6' } },
    boxShadow: { card: '0 1px 2px rgba(16,18,34,.04), 0 1px 3px rgba(16,18,34,.03)', pop: '0 12px 32px -8px rgba(16,18,34,.18)' },
  } },
}
