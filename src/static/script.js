
document.addEventListener("DOMContentLoaded", function () {

    const messages = document.querySelectorAll(".message");

    messages.forEach(function (message) {

        // 顯示 2 秒後開始淡出
        setTimeout(function () {
            message.classList.add("fade-out");
        }, 2000);

        // 等淡出動畫結束後移除元素
        setTimeout(function () {
            message.remove();
        }, 2500);

    });

});
