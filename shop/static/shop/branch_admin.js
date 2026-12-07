(function () {
    const bank = document.getElementById("id_bank_code");
    const account = document.getElementById("id_account_number");
    const accountName = document.getElementById("id_bank_account_name");
    if (!bank || !account || !accountName) return;

    let timer;
    let requestId = 0;
    let activeRequest = null;

    async function resolveAccount() {
        const currentRequestId = ++requestId;
        const accountNumber = account.value;
        const bankCode = bank.value;
        if (!/^\d{10}$/.test(accountNumber) || !bankCode) {
            accountName.value = "";
            accountName.setCustomValidity("");
            return;
        }

        if (activeRequest) activeRequest.abort();
        const controller = new AbortController();
        activeRequest = controller;
        accountName.value = "Verifying…";
        accountName.setCustomValidity("");
        const csrf = document.querySelector("[name=csrfmiddlewaretoken]");
        try {
            const response = await fetch(bank.dataset.resolveUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-CSRFToken": csrf ? csrf.value : "",
                },
                body: new URLSearchParams({
                    account_number: accountNumber,
                    bank_code: bankCode,
                }),
                signal: controller.signal,
            });
            const data = await response.json();
            if (
                currentRequestId !== requestId ||
                accountNumber !== account.value ||
                bankCode !== bank.value
            ) return;
            if (!response.ok || typeof data.account_name !== "string") {
                throw new Error(data.error || "Could not verify this account.");
            }
            accountName.value = data.account_name;
        } catch (error) {
            if (error.name === "AbortError" || currentRequestId !== requestId) return;
            accountName.value = "";
            accountName.setCustomValidity(
                error.message || "Could not verify this account. Check your connection and try again."
            );
            accountName.reportValidity();
        } finally {
            if (activeRequest === controller) activeRequest = null;
        }
    }

    function scheduleResolution() {
        window.clearTimeout(timer);
        requestId += 1;
        if (activeRequest) {
            activeRequest.abort();
            activeRequest = null;
        }
        timer = window.setTimeout(resolveAccount, 350);
    }
    bank.addEventListener("change", scheduleResolution);
    account.addEventListener("input", scheduleResolution);
})();
