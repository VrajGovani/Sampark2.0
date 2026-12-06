/* PaddleOCR.js 0.4.2 and PP-OCRv6 tiny. Model assets are served by Connectra. */
(() => {
    let session;
    let pendingRead = null;
    const modelAsset = kind => ({url:`/static/ocr/PP-OCRv6_tiny_${kind}_onnx_infer.tar`});

    function load() {
        if (!session) {
            session = import('https://cdn.jsdelivr.net/npm/@paddleocr/paddleocr-js@0.4.2/+esm')
                .then(({PaddleOCR}) => PaddleOCR.create({
                    lang: 'en',
                    ocrVersion: 'PP-OCRv6',
                    textDetectionModelName: 'PP-OCRv6_tiny_det',
                    textDetectionModelAsset: modelAsset('det'),
                    textRecognitionModelName: 'PP-OCRv6_tiny_rec',
                    textRecognitionModelAsset: modelAsset('rec'),
                    ortOptions: {
                        backend: 'wasm',
                        numThreads: 1,
                        wasmPaths: 'https://cdn.jsdelivr.net/npm/onnxruntime-web@1.26.0/dist/'
                    }
                }))
                .catch(error => {
                    session = null;
                    throw error;
                });
        }
        return session;
    }

    function plateMatches(items, extract) {
        const results = new Map();
        function add(text, score) {
            for (const plate of extract(text)) {
                results.set(plate, Math.max(results.get(plate) || 0, score));
            }
        }
        const lines = items.filter(item => item.score >= .78 && item.poly?.length === 4).map(item => {
            const xs = item.poly.map(point => point[0]);
            const ys = item.poly.map(point => point[1]);
            return {...item, left:Math.min(...xs), right:Math.max(...xs), top:Math.min(...ys), bottom:Math.max(...ys)};
        });
        for (const first of lines) {
            if (first.score >= .86) add(first.text, first.score);
            for (const second of lines) {
                const height = Math.max(first.bottom-first.top, second.bottom-second.top);
                const width = Math.min(first.right-first.left, second.right-second.left);
                const overlap = Math.min(first.right,second.right)-Math.max(first.left,second.left);
                const verticalGap = (second.top+second.bottom-first.top-first.bottom)/2;
                // Combine two rows only when their boxes align and are close together.
                if (verticalGap > height*.15 && verticalGap < height*1.7 && overlap > width*.45) {
                    add(`${first.text}\n${second.text}`, Math.min(first.score,second.score));
                }
            }
        }
        return [...results].sort((a,b) => b[1]-a[1]).slice(0,3).map(([plate]) => plate);
    }

    async function read(reader, image, guide, extract, active) {
        const whole = {x:0, y:0, width:image.width, height:image.height};
        const detail = guide || window.ConnectraPlateImage.regions(image)[0];
        for (const region of (guide ? [guide, whole] : [whole, detail].filter(Boolean))) {
            // A previous inference may still be settling after the dialog was closed.
            if (pendingRead) await pendingRead.catch(() => {});
            if (!active()) return [];
            const canvas = window.ConnectraPlateImage.prepare(image, region);
            const work = reader.predict(canvas, {
                textDetLimitSideLen: 960,
                textDetLimitType: 'max',
                textRecScoreThresh: .78
            });
            pendingRead = work;
            try {
                const [result] = await work;
                if (!active()) return [];
                const plates = plateMatches(result.items, extract);
                if (plates.length) return plates;
            } finally {
                if (pendingRead === work) pendingRead = null;
            }
        }
        return [];
    }

    window.ConnectraPaddleReader = {load, read};
})();
