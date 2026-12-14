/* globals jQuery, document */
(function ($, undefined) {
    var $document = $(document);
    $document.ready(function () {
        var $postContent = $('.post-content');
        var postTitleLink = $('.post-title a');
        var container = $('.content');
        var goToTop = $('.go-to-top');
        var win = $(window);
        var windowHeight = win.height();
        var timeoutHandler;

        /*
            Fix video size.
         */
        $postContent.fitVids();


        /*
            Scroll To Top button
         */
        win.on('scroll', function () {
            var top = $(this).scrollTop();
            if (top > windowHeight / 2 && !goToTop.is(':visible')) {
                goToTop.fadeIn();
            }
            if (top <= windowHeight / 2 && goToTop.is(':visible')) {
                goToTop.fadeOut();
            }
            if (timeoutHandler) {
                clearTimeout(timeoutHandler);
            }

            goToTop.removeClass('less-opacity');
            timeoutHandler = setTimeout(function () {
                goToTop.addClass('less-opacity');
            }, 2000);
        });
        goToTop.on('click', function () {
            $('body, html').animate({ scrollTop: 0 });
        });


        /*
            Disqus comments
        */
        function loadDisqusComments() {
          if(config.disqus_shortname != ''){
      		    var disqus_shortname = config.disqus_shortname;
      		      (function() {
      		          var dsq = document.createElement('script');
                    dsq.type = 'text/javascript'; dsq.async = true;
      		          dsq.src = '//' + disqus_shortname + '.disqus.com/embed.js';
                    dsq.setAttribute('data-timestamp', + new Date());
      		          (document.getElementsByTagName('head')[0] ||
                      document.getElementsByTagName('body')[0]).appendChild(dsq);
      			})();
      		}
        }

        $('.view-comments').click(function(){
      	   loadDisqusComments();
      	    $(this).fadeOut(400);
      	});

    });
})(jQuery);
