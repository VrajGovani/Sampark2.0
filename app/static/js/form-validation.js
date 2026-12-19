(() => {
    const platePattern = '(?:[A-Z]{2}(?:[0-9]{2}[A-Z]{0,3}|[0-9][A-Z]{1,3})(?!0+$)[0-9]{1,4}|[0-9]{2}BH(?!0000)[0-9]{4}[A-Z]{1,2})';
    const normalize = value => value.replace(/[^A-Za-z0-9]/g, '').toUpperCase();
    const emailPattern = '[^\\s@]+@[^\\s@]+\\.[^\\s@]+';
    for (const id of ['login-phone', 'recovery-identifier']) {
        const input = document.getElementById(id);
        if (!input) continue;
        const login = id === 'login-phone';
        input.maxLength = login ? 120 : 11;
        input.pattern = login ? '(?:[0-9]{10}|' + emailPattern + ')' : '(?:[0-9]{10}|' + platePattern + ')';
        input.title = login ? 'Enter a 10-digit mobile number or a valid email address.' : 'Enter a 10-digit mobile number or vehicle plate.';
        function normalizeIdentifier(value) {
            const trimmed = value.trim();
            if (/^[+0-9 ()-]+$/.test(trimmed)) {
                const digits = trimmed.replace(/\D/g, '');
                return digits.length === 12 && digits.startsWith('91') ? digits.slice(2) : digits;
            }
            return login ? trimmed : normalize(trimmed);
        }
        input.addEventListener('beforeinput', event => {
            if (!event.data || event.isComposing) return;
            const proposed = input.value.slice(0, input.selectionStart) + event.data + input.value.slice(input.selectionEnd);
            if (/^[0-9]+$/.test(proposed) && proposed.length > 10) event.preventDefault();
        });
        input.addEventListener('input', () => {
            if (/^[0-9]+$/.test(input.value) && input.value.length > 10) input.value = input.value.slice(0, 10);
            input.setCustomValidity('');
        });
        input.addEventListener('paste', event => {
            event.preventDefault();
            const start = input.selectionStart ?? input.value.length, end = input.selectionEnd ?? start;
            const value = normalizeIdentifier(input.value.slice(0,start) + event.clipboardData.getData('text') + input.value.slice(end));
            const limit = /^\d+$/.test(value) ? 10 : (login ? 120 : 11);
            if (value.length > limit) { input.setCustomValidity('This entry is too long. Check the mobile number or email/plate.'); input.reportValidity(); return; }
            input.value = value; input.setCustomValidity(''); input.dispatchEvent(new Event('input',{bubbles:true}));
        });
        input.addEventListener('blur', () => { input.value = normalizeIdentifier(input.value); });
    }
    document.querySelectorAll('input[type="email"]').forEach(input => {
        input.maxLength = 120;
        input.pattern = emailPattern;
        input.addEventListener('input', () => input.setCustomValidity(''));
        input.addEventListener('paste', event => {
            const pasted = event.clipboardData.getData('text').trim();
            const value = input.value.slice(0,input.selectionStart ?? input.value.length) + pasted + input.value.slice(input.selectionEnd ?? input.value.length);
            if (value.length > 120) {
                event.preventDefault(); input.setCustomValidity('Email addresses can contain at most 120 characters.'); input.reportValidity();
            }
        });
        input.addEventListener('blur', () => { input.value = input.value.trim(); });
    });
    document.querySelectorAll('input[type="password"]').forEach(input => {
        input.maxLength = 72;
        input.addEventListener('input', () => {
            input.setCustomValidity(new TextEncoder().encode(input.value).length > 72 ? 'This password is too long. Please use a shorter password.' : '');
        });
    });
    document.querySelectorAll('#search-plate, #reg-vehicle, #dashboard-plate, #scan-result').forEach(input => {
        input.maxLength = 11;
        input.minLength = 5;
        input.pattern = platePattern;
        input.title = 'Enter a vehicle plate such as GJ01AB1234 or 22BH1234AA.';
        if (normalize(input.value).length <= 11) input.value = normalize(input.value);
        function update() {
            const cursor = input.selectionStart;
            const prefix = input.value.slice(0, cursor);
            input.value = normalize(input.value).slice(0, 11);
            if (cursor !== null) input.setSelectionRange(normalize(prefix).length, normalize(prefix).length);
            input.setCustomValidity('');
        }
        input.addEventListener('input', update);
        input.addEventListener('paste', event => {
            const text = event.clipboardData?.getData('text');
            if (text === undefined) return;
            event.preventDefault();
            const start = input.selectionStart ?? input.value.length;
            const end = input.selectionEnd ?? start;
            const value = normalize(input.value.slice(0, start) + text + input.value.slice(end));
            if (value.length > 11) {
                input.setCustomValidity('Vehicle numbers can contain at most 11 letters and digits.');
                input.reportValidity();
                return;
            }
            input.value = value;
            input.setCustomValidity('');
            input.setSelectionRange(normalize(input.value.slice(0, start)).length + normalize(text).length,
                                    normalize(input.value.slice(0, start)).length + normalize(text).length);
            input.dispatchEvent(new Event('input', {bubbles:true}));
        });
    });
    document.querySelectorAll('input[type="tel"]').forEach(input => {
        input.inputMode = 'numeric';
        input.maxLength = 10;
        input.pattern = '[0-9]{10}';
        input.title = 'Enter a 10-digit mobile number.';
        const phone = value => {
            const digits = value.replace(/\D/g, '');
            return digits.length === 12 && digits.startsWith('91') ? digits.slice(2) : digits;
        };
        if (phone(input.value).length === 10) input.value = phone(input.value);
        input.addEventListener('input', () => { input.value = input.value.replace(/\D/g, '').slice(0, 10); input.setCustomValidity(''); });
        input.addEventListener('paste', event => {
            event.preventDefault();
            const digits = phone(event.clipboardData.getData('text'));
            if (digits.length !== 10) { input.setCustomValidity('Paste a 10-digit mobile number.'); input.reportValidity(); return; }
            input.value = digits; input.setCustomValidity(''); input.dispatchEvent(new Event('input', {bubbles:true}));
        });
    });
    for (const [passwordId, confirmationId] of [['new-password','confirm-password'], ['reset-password','reset-confirmation']]) {
        const password = document.getElementById(passwordId), confirmation = document.getElementById(confirmationId);
        if (!password || !confirmation) continue;
        const validate = () => confirmation.setCustomValidity(new TextEncoder().encode(confirmation.value).length > 72 ? 'This password is too long. Please use a shorter password.' : confirmation.value && confirmation.value !== password.value ? 'Passwords do not match.' : '');
        password.addEventListener('input', validate); confirmation.addEventListener('input', validate);
    }
})();
