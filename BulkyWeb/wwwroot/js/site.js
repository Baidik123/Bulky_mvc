// Please see documentation at https://learn.microsoft.com/aspnet/core/client-side/bundling-and-minification
// for details on configuring this project to bundle and minify static web assets.

// Dark mode toggle: the saved theme is applied early in _Layout; this handles clicks.
// Right sidebar toggle: shows/hides the right sidebar from the navbar button.
document.addEventListener("DOMContentLoaded", function () {
    var button = document.getElementById("rightSidebarToggle");
    var sidebar = document.getElementById("rightSidebar");
    if (!button || !sidebar) {
        return;
    }
    button.addEventListener("click", function () {
        var hidden = sidebar.classList.toggle("d-none");
        button.setAttribute("aria-expanded", hidden ? "false" : "true");
    });
});

document.addEventListener("DOMContentLoaded", function () {
    var toggle = document.getElementById("darkModeToggle");
    if (!toggle) {
        return;
    }
    toggle.addEventListener("click", function () {
        var isDark = document.documentElement.classList.toggle("dark-mode");
        localStorage.setItem("theme", isDark ? "dark" : "light");
    });
});
