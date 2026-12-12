module.exports = {
    content: ['../app/templates/**/*.html', '../app/static/js/**/*.js', '!../app/static/js/lucide-*.min.js'],
    theme: {
        extend: {
            colors: {
                brand: {50: '#eef2ff', 100: '#e0e7ff', 500: '#4f46e5', 600: '#4338ca', 700: '#3730a3', 900: '#1e1b4b'}
            }
        }
    }
};
