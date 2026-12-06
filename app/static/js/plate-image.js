/* Local image preparation for the plate scanner. No photos leave the browser. */
(() => {
    function regions(image, area = null) {
        const {x: offsetX, y: offsetY, width: areaWidth, height: areaHeight} = area || {
            x:0, y:0, width:image.width, height:image.height
        };
        const scale = Math.min(1, 900 / Math.max(areaWidth, areaHeight));
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(areaWidth * scale));
        canvas.height = Math.max(1, Math.round(areaHeight * scale));
        const ctx = canvas.getContext('2d', {willReadFrequently: true});
        ctx.drawImage(image, offsetX, offsetY, areaWidth, areaHeight, 0, 0, canvas.width, canvas.height);
        const {data} = ctx.getImageData(0, 0, canvas.width, canvas.height);
        const width = canvas.width, height = canvas.height;
        const mask = new Uint8Array(width * height), queue = new Int32Array(mask.length);
        for (let i = 0; i < mask.length; i++) {
            const r = data[i*4], g = data[i*4+1], b = data[i*4+2];
            mask[i] = Math.min(r,g,b) > 155 && Math.max(r,g,b)-Math.min(r,g,b) < 60 ? 1 : 0;
        }
        const found = [];
        for (let i = 0; i < mask.length; i++) {
            if (!mask[i]) continue;
            let head = 0, tail = 1, left = width, top = height, right = 0, bottom = 0;
            queue[0] = i; mask[i] = 0;
            while (head < tail) {
                const p = queue[head++], x = p % width, y = Math.floor(p / width);
                left = Math.min(left,x); right = Math.max(right,x); top = Math.min(top,y); bottom = Math.max(bottom,y);
                const neighbors = [x ? p-1 : -1, x+1 < width ? p+1 : -1, y ? p-width : -1, y+1 < height ? p+width : -1];
                for (const n of neighbors) if (n >= 0 && mask[n]) { mask[n] = 0; queue[tail++] = n; }
            }
            const w = right-left+1, h = bottom-top+1, ratio = w/h, fill = tail/(w*h);
            const maximumArea = area ? .9 : .15;
            if (w < 45 || h < 15 || ratio < 1.2 || ratio > 6 || fill < .3 || w*h > width*height*maximumArea) continue;
            const pad = Math.round(h*.12);
            found.push({x: offsetX+Math.max(0,left-pad)/scale, y: offsetY+Math.max(0,top-pad)/scale,
                width: Math.min(width-left+pad,w+pad*2)/scale, height: Math.min(height-top+pad,h+pad*2)/scale,
                score: fill * Math.sqrt(tail)});
        }
        return found.sort((a,b) => b.score-a.score).slice(0,4);
    }
    function prepare(image, region, angle = 0, enhance = false) {
        region = Object.fromEntries(['x','y','width','height'].map(key => [key,Math.round(region[key])]));
        region.width = Math.max(1,Math.min(region.width,image.width-region.x));
        region.height = Math.max(1,Math.min(region.height,image.height-region.y));
        const radians = angle*Math.PI/180, cosine = Math.abs(Math.cos(radians)), sine = Math.abs(Math.sin(radians));
        const scale = Math.min(4, 1600/Math.max(region.width,region.height));
        const w = region.width*scale, h = region.height*scale;
        const canvas = document.createElement('canvas');
        canvas.width = Math.ceil(w*cosine+h*sine)+40; canvas.height = Math.ceil(w*sine+h*cosine)+40;
        const ctx = canvas.getContext('2d', {willReadFrequently: true});
        ctx.fillStyle = '#fff'; ctx.fillRect(0,0,canvas.width,canvas.height);
        ctx.translate(canvas.width/2,canvas.height/2); ctx.rotate(radians);
        ctx.drawImage(image,region.x,region.y,region.width,region.height,-w/2,-h/2,w,h);
        if (enhance) {
            const pixels = ctx.getImageData(0,0,canvas.width,canvas.height);
            for (let i=0;i<pixels.data.length;i+=4) {
                const gray = .299*pixels.data[i]+.587*pixels.data[i+1]+.114*pixels.data[i+2];
                const value = Math.max(0,Math.min(255,(gray-65)*1.7));
                pixels.data[i]=pixels.data[i+1]=pixels.data[i+2]=value;
            }
            ctx.putImageData(pixels,0,0);
        }
        return canvas;
    }
    async function read(worker, image, selections, extract, active, guided = false) {
        const recognize = async (canvas, mode = '11', whitelist = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789') => {
            if (!active()) throw new Error('cancelled');
            await worker.setParameters({tessedit_char_whitelist: whitelist, tessedit_pageseg_mode: mode});
            const {data} = await worker.recognize(canvas);
            if (!active()) throw new Error('cancelled');
            return data.text;
        };
        if (guided) {
            // The viewfinder already limits the scene to the plate. Try layouts for both plate shapes.
            const frame = selections[selections.length-1];
            for (const [mode, enhance] of [['6',false], ['7',true]]) {
                const plates = extract(await recognize(prepare(image, frame, 0, enhance), mode));
                if (plates.length) return plates;
            }
        }
        for (const region of selections) {
            for (const angle of [0, 10, -10]) {
                const text = await recognize(prepare(image, region, angle, true));
                const plates = extract(text);
                if (plates.length) return plates;
                // A motorcycle often has the state/district above the rest of the number.
                const prefix = text.toUpperCase().split(/\n/).map(line => line.replace(/[^A-Z0-9]/g,''))
                    .find(line => /^[A-Z]{2}[0-9]{2}[A-Z]{0,2}$/.test(line));
                if (!prefix || region.width/region.height > 3.2) continue;
                const lower = {x:region.x+region.width*.18,y:region.y+region.height*.42,
                    width:region.width*.72,height:region.height*.5};
                const tail = (await recognize(prepare(image,lower), '7')).replace(/[^A-Z0-9]/g,'');
                // Read an ambiguous leading glyph independently rather than guessing a letter.
                let corrected = tail;
                if (/^[1I][0-9]{4}$/.test(tail)) {
                    const first = {x:region.x+region.width*.21,y:region.y+region.height*.5,
                        width:region.width*.195,height:region.height*.41};
                    const letter = (await recognize(prepare(image,first),'13','ABCDEFGHIJKLMNOPQRSTUVWXYZ')).trim();
                    if (/^[A-Z]$/.test(letter)) corrected = letter+tail.slice(1);
                }
                const combined = extract(prefix+corrected);
                if (combined.length) return combined;
            }
        }
        return [];
    }
    window.ConnectraPlateImage = {regions, prepare, read};
})();
