// Please see documentation at https://learn.microsoft.com/aspnet/core/client-side/bundling-and-minification
// for details on configuring this project to bundle and minify static web assets.

// Dark mode toggle: the saved theme is applied early in _Layout; this handles clicks.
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
