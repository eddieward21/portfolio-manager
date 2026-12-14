const removeDialog = document.querySelector("#research-remove-dialog");
const removeForm = document.querySelector("#research-remove-form");
const removeMessage = document.querySelector("#research-remove-message");

for (const button of document.querySelectorAll("[data-remove-url]")) {
    button.addEventListener("click", () => {
        removeForm.action = button.dataset.removeUrl;
        removeMessage.textContent = `Remove ${button.dataset.removeTicker} from your Research list?`;
        removeDialog.showModal();
    });
}

document.querySelector("#research-remove-cancel").addEventListener("click", () => {
    removeDialog.close();
});
