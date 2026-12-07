(function () {
    const root = document.getElementById("site-content-admin");
    if (!root) return;

    const csrfInput = root.querySelector("[name=csrfmiddlewaretoken]");
    const aboutForm = document.getElementById("about-content-form");
    const serviceForm = document.getElementById("service-form");
    const dialog = document.getElementById("service-dialog");
    const servicesList = document.getElementById("services-list");
    const aboutStatus = document.getElementById("site-content-status");
    const servicesStatus = document.getElementById("services-status");

    function showStatus(target, message, isError) {
        target.textContent = message;
        target.classList.toggle("errornote", Boolean(isError));
        target.classList.toggle("messagelist", Boolean(message) && !isError);
    }

    function getErrorMessage(data) {
        if (data && data.error) return data.error;
        if (data && data.errors) {
            return Object.values(data.errors).flat().join(" ");
        }
        return "The request could not be completed. Please try again.";
    }

    async function requestJson(url, method, payload) {
        const options = {
            method: method,
            headers: {
                Accept: "application/json",
                "X-CSRFToken": csrfInput.value,
            },
            credentials: "same-origin",
        };
        if (payload) {
            options.headers["Content-Type"] = "application/json";
            options.body = JSON.stringify(payload);
        }
        const response = await fetch(url, options);
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(getErrorMessage(data));
        return data;
    }

    function safeImageUrl(value) {
        const candidate = String(value || "").trim();
        if (!candidate) return "";
        try {
            const url = new URL(candidate, window.location.origin);
            if (url.protocol === "https:") return url.href;
            if (url.protocol === "http:" && url.origin === window.location.origin) {
                return url.href;
            }
        } catch (error) {
            return "";
        }
        return "";
    }

    async function loadAbout() {
        try {
            const content = await requestJson(root.dataset.aboutReadUrl, "GET");
            aboutForm.elements.title.value = content.title || "";
            aboutForm.elements.subtitle.value = content.subtitle || "";
            aboutForm.elements.description.value = content.description || "";
            aboutForm.elements.image_url.value = content.image_url || "";
            showStatus(aboutStatus, "", false);
        } catch (error) {
            showStatus(aboutStatus, error.message, true);
        }
    }

    function renderServiceIcon(value, title) {
        const imageUrl = safeImageUrl(value);
        if (imageUrl) {
            const image = document.createElement("img");
            image.src = imageUrl;
            image.alt = "";
            image.className = "h-10 w-10 rounded object-cover";
            image.onerror = function () {
                image.replaceWith(document.createTextNode("✦"));
            };
            return image;
        }
        const icon = document.createElement("span");
        icon.textContent = value || title.slice(0, 1) || "✦";
        icon.setAttribute("aria-hidden", "true");
        return icon;
    }

    function renderServices(services) {
        servicesList.replaceChildren();
        if (!services.length) {
            const emptyMessage = document.createElement("p");
            emptyMessage.textContent = "No services yet. Add the first service card.";
            servicesList.appendChild(emptyMessage);
            return;
        }

        services.forEach(service => {
            const card = document.createElement("article");
            card.className = "service-admin-item";
            const icon = document.createElement("div");
            icon.className = "service-admin-icon";
            icon.appendChild(renderServiceIcon(service.icon_or_image, service.title || ""));
            const title = document.createElement("h3");
            title.textContent = service.title || "";
            const description = document.createElement("p");
            description.textContent = service.description || "";
            const order = document.createElement("p");
            order.textContent = `Display order: ${service.display_order}`;
            const actions = document.createElement("div");
            actions.className = "service-admin-actions";

            const editButton = document.createElement("button");
            editButton.type = "button";
            editButton.textContent = "Edit";
            editButton.addEventListener("click", function () {
                openServiceDialog(service);
            });

            const deleteButton = document.createElement("button");
            deleteButton.type = "button";
            deleteButton.textContent = "Delete";
            deleteButton.addEventListener("click", function () {
                deleteService(service);
            });

            actions.append(editButton, deleteButton);
            card.append(icon, title, description, order, actions);
            servicesList.appendChild(card);
        });
    }

    async function loadServices() {
        try {
            const data = await requestJson(root.dataset.servicesReadUrl, "GET");
            renderServices(Array.isArray(data.services) ? data.services : []);
            showStatus(servicesStatus, "", false);
        } catch (error) {
            showStatus(servicesStatus, error.message, true);
        }
    }

    function openServiceDialog(service) {
        serviceForm.reset();
        document.getElementById("service-id").value = service ? service.id : "";
        document.getElementById("service-dialog-title").textContent =
            service ? "Edit service" : "Add service";
        document.getElementById("service-title").value = service ? service.title : "";
        document.getElementById("service-description").value = service ? service.description : "";
        document.getElementById("service-icon").value = service ? service.icon_or_image : "";
        document.getElementById("service-order").value = service ? service.display_order : 0;
        dialog.showModal();
    }

    async function deleteService(service) {
        if (!window.confirm(`Delete "${service.title}" from the homepage?`)) return;
        try {
            await requestJson(`${root.dataset.servicesUrl}${service.id}/`, "DELETE");
            showStatus(servicesStatus, "Service deleted.", false);
            await loadServices();
        } catch (error) {
            showStatus(servicesStatus, error.message, true);
        }
    }

    aboutForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const payload = {
            title: aboutForm.elements.title.value.trim(),
            subtitle: aboutForm.elements.subtitle.value.trim(),
            description: aboutForm.elements.description.value.trim(),
            image_url: aboutForm.elements.image_url.value.trim(),
        };
        try {
            await requestJson(root.dataset.aboutUrl, "PUT", payload);
            showStatus(aboutStatus, "About section saved.", false);
        } catch (error) {
            showStatus(aboutStatus, error.message, true);
        }
    });

    serviceForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const serviceId = document.getElementById("service-id").value;
        const payload = {
            title: document.getElementById("service-title").value.trim(),
            description: document.getElementById("service-description").value.trim(),
            icon_or_image: document.getElementById("service-icon").value.trim(),
            display_order: Number(document.getElementById("service-order").value),
        };
        try {
            const url = serviceId
                ? `${root.dataset.servicesUrl}${serviceId}/`
                : root.dataset.servicesUrl;
            await requestJson(url, serviceId ? "PUT" : "POST", payload);
            dialog.close();
            showStatus(servicesStatus, "Service saved.", false);
            await loadServices();
        } catch (error) {
            showStatus(servicesStatus, error.message, true);
        }
    });

    document.getElementById("add-service-button").addEventListener("click", function () {
        openServiceDialog(null);
    });
    document.getElementById("cancel-service-button").addEventListener("click", function () {
        dialog.close();
    });

    loadAbout();
    loadServices();
})();
